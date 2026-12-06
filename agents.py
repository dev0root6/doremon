"""Google ADK agents (Gemini) for split / hop judge / verdict, with typed outputs."""
import asyncio
import json
import os
import re

import httpx

from tracing import observe, update_generation
import uuid

from google.adk.agents import LlmAgent
from google.adk.runners import InMemoryRunner
from google.genai import types
from pydantic import BaseModel, Field

import logging
for _n in ("google_adk", "google.adk", "google_genai"):
    logging.getLogger(_n).setLevel(logging.CRITICAL)  # ADK logs full tracebacks; we report errors ourselves

os.environ.setdefault("GOOGLE_GENAI_USE_VERTEXAI", "FALSE")
MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")
CFG = types.GenerateContentConfig(temperature=0)


# ---------- schemas ----------
class Statement(BaseModel):
    text: str = Field(description="atomic checkable statement, copied verbatim in the claim's language")
    query: str = Field(description="short web search query in the same language")


class SplitOut(BaseModel):
    statements: list[Statement]


class HopOut(BaseModel):
    id: int
    label: str = Field(description="one of: matches, rounded, changed, misquoted")
    why: str


class HopsOut(BaseModel):
    hops: list[HopOut]


class VerdictOut(BaseModel):
    verdict: str = Field(description="one of: matches, rounded, changed, misquoted, no original source found")
    summary: str


# ---------- agents ----------
splitter = LlmAgent(
    name="claim_splitter", model=MODEL, output_schema=SplitOut, generate_content_config=CFG,
    instruction=(
        "Split the user's claim into at most 2 atomic, checkable factual statements. "
        "Keep the claim's ORIGINAL language and script. Copy names, numbers and quoted words "
        "character-for-character; never paraphrase into reported speech. "
        "If the claim is a single quote or headline, return it unchanged as one statement. "
        "For each give a short web search query (same language, key name + key words)."
    ),
)

hop_judge = LlmAgent(
    name="hop_judge", model=MODEL, output_schema=HopsOut, generate_content_config=CFG,
    instruction=(
        "You get the ORIGINAL source wording and numbered VERSIONS. For EACH version, compare it to the original. "
        "Judge only the words, "
        "not whether the page agrees or debunks it. Label exactly one: "
        "matches (same meaning), rounded (numbers approximated/softened), "
        "changed (meaning, scope, or numbers materially altered), "
        "misquoted (words attributed/quoted that the original did not say). "
        "Be strict with quotations: if a version puts words in quotes or attributes them to the speaker and ANY word "
        "differs in a way that shifts meaning (pronoun, subject, tense, negation, number), label it misquoted. "
        "Extra surrounding context, partial quotes and stutter/filler removal still count as matches. Give one short sentence why. "
        "Return one entry per version id."
    ),
)

verdict_judge = LlmAgent(
    name="verdict_judge", model=MODEL, output_schema=VerdictOut, generate_content_config=CFG,
    instruction=(
        "You are a fact-tracing judge. Given a user CLAIM, the EARLIEST verified source wording and the "
        "chain of repeats, decide how the CLAIM relates to the earliest source: matches, rounded, changed, "
        "misquoted, or no original source found (if the earliest source does not actually contain the claim). "
        "A source that quotes the claim in order to debunk it still CONTAINS the claim; judge wording, not truth. "
        "Judge strictly from the given text. Summary: 2 sentences, what the original said and how it drifted."
    ),
)


async def _run_async(agent: LlmAgent, text: str) -> dict | None:
    runner = InMemoryRunner(agent=agent, app_name="reality_check")
    sid = uuid.uuid4().hex
    await runner.session_service.create_session(app_name="reality_check", user_id="u", session_id=sid)
    msg = types.Content(role="user", parts=[types.Part(text=text)])
    final = None
    async for ev in runner.run_async(user_id="u", session_id=sid, new_message=msg):
        if ev.is_final_response() and ev.content and ev.content.parts:
            final = "".join(p.text or "" for p in ev.content.parts)
    return json.loads(final) if final else None


# OpenRouter tries these in order (paid model first if OPENROUTER_MODEL set; free models as backup).
OPENROUTER_MODELS = [os.environ.get("OPENROUTER_MODEL", "google/gemini-3.5-flash-lite"),  # ~$0.00003/call
                     "nvidia/nemotron-3.5-super-vl:free",
                     "baidu/ernie-5.5-flash-preview:free"]


def _openrouter(agent: LlmAgent, text: str) -> dict | None:
    """Fallback: same instruction + output schema, sent to OpenRouter (OpenAI-compatible API)."""
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        return None
    schema = json.dumps(agent.output_schema.model_json_schema())
    r = httpx.post(
        "https://openrouter.ai/api/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}", "X-Title": "Reality Check"},
        json={
            "models": OPENROUTER_MODELS[:3],  # OpenRouter routes to the next on error/limit
            "temperature": 0,
            "max_tokens": 2000,  # low cap: account balance is small; default 65k reservation gets 402
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": f"{agent.instruction}\nReturn ONLY JSON matching this JSON schema:\n{schema}"},
                {"role": "user", "content": text},
            ],
        },
        timeout=90,
    )
    r.raise_for_status()
    content = r.json()["choices"][0]["message"]["content"].strip()
    content = re.sub(r"^```(?:json)?|```$", "", content).strip()
    return agent.output_schema.model_validate_json(content).model_dump()


@observe(name="llm", as_type="generation", capture_input=False, capture_output=False)
def run_json(agent: LlmAgent, text: str) -> dict | None:
    """Google ADK (Gemini) first; on any failure (429 quota, outage, bad JSON) fall back to OpenRouter.
    Result dict carries `_provider` = "gemini-adk" | "openrouter". Safe inside worker threads."""
    if os.environ.get("GOOGLE_API_KEY") or os.environ.get("GEMINI_API_KEY"):
        try:
            d = asyncio.run(_run_async(agent, text))
            if d is not None:
                update_generation(name=agent.name, model=MODEL, input=text, output=d, metadata={"provider": "gemini-adk"})
                return {**d, "_provider": "gemini-adk"}
        except Exception as e:
            print(f"adk {agent.name} failed, falling back to OpenRouter:", str(e)[:160])
    try:
        d = _openrouter(agent, text)
        if d is not None:
            update_generation(name=agent.name, model=OPENROUTER_MODELS[0], input=text, output=d,
                              metadata={"provider": "openrouter", "fallback": True})
            return {**d, "_provider": "openrouter"}
    except Exception as e:
        print(f"openrouter {agent.name} failed:", str(e)[:200])
    update_generation(name=agent.name, input=text, level="ERROR", status_message="all providers failed")
    return None
