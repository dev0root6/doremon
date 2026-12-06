# Doremon

**Paste any claim. Trace it to the source.**

Doremon finds every page that repeated a claim, follows it back to the earliest verified original, and shows each step with the exact wording. It flags where the claim was **rounded**, **changed** or **misquoted**, or says **no original source found**.

Built in one hour at the *Reality Check* buildathon in Bangalore (NoClue × TinyFish).

---

![Doremon verdict](demo/shot-verdict.png)

Demo video (58 s): [demo/doremon-demo.mp4](demo/doremon-demo.mp4)

## Example

Claim: `they brought us whole binders full of women`

| Date | Source | Flag | Wording |
|---|---|---|---|
| 2012-10-17 | npr.org | **origin** | "And they brought us whole binders full of women." (matches the Wayback snapshot of 2012-10-18) |
| 2012-10-17 | theatlantic.com | matches | "…and they brought us whole binders full of women." |
| 2012-10-18 | whyy.org | **changed** | "And **I** brought us whole binders full of – of women." (pronoun changed from "they" to "I") |
| 2017-04-12 | npr.org | matches | "And they brought us whole binders full of women." |

**Verdict: matches.** The claim uses the original 2012 debate wording; one outlet changed who did the action.

---

## How it works

```
claim ─▶ 1 Split ─▶ 2 Ledger ─▶ 3 Trace ─▶ 4 Verify ─▶ 5 Verdict ─▶ 6 Show
         ADK agent   TinySearch   earliest     verbatim +   rules +      streaming
                     TinyFetch    verified     Wayback      ADK judges   timeline UI
                                  (+TinyResearch)  Machine
```

| Step | What happens | Tech |
|---|---|---|
| **1 Split** | Breaks the claim into at most 2 checkable statements. Keeps the original language and copies names and quotes exactly (tested in Tamil). | Google ADK `LlmAgent` with a typed output schema |
| **2 Ledger** | Searches web and news for the raw claim and the agent's query, then reads up to 10 pages in one batch. | TinyFish **TinySearch** and **TinyFetch** (official SDK) |
| **3 Trace** | The earliest verified page is treated as the origin. Optional deep trace runs TinyResearch in the background and puts every source it returns through the same checks. | TinyFish **TinyResearch** (opt-in, paid) |
| **4 Verify** | Plain Python: the quote must appear word for word on the page, enough of the claim's words must be present (stops matches on a name alone), and the page must have a date. The **Wayback Machine** then confirms the quote in archived snapshots, dates undated pages by their first capture, and recovers dead links. | `rapidfuzz`, Wayback CDX and Availability APIs |
| **5 Verdict** | Rules handle identical wording and number drift (47.3% → 47% is *rounded*). Everything else goes to an ADK hop judge (one batched call) and a verdict agent. | Google ADK (Gemini), **OpenRouter fallback** |
| **6 Show** | A web UI streams each step live: verdict card, original quote, and a timeline of every repeat with its flag, reason, source and Wayback link. | FastAPI and server-sent events, plain HTML/CSS/JS |

### Reliability
- **LLM fallback chain:** Gemini through ADK, then OpenRouter (`gemini-3.5-flash-lite`, then two free models), then rule-based answers.
- **Rate limits:** each claim needs only 3 Gemini calls; Wayback lookups are throttled and fall back to the Availability API; TinyFetch timeouts are retried.
- **Caching:** every run is cached in `cache/` and replays instantly for demos.

### Observability (Langfuse)
Set the Langfuse keys and every claim becomes one trace in [Langfuse](https://langfuse.com):

```
trace_claim (chain)
├─ split / judge_hops / verdict (agent)
│   └─ llm (generation): model, provider (gemini-adk or openrouter), input and output
│       └─ ADK spans: invoke_agent, generate_content (captured automatically)
├─ tinyfish.search / tinyfish.fetch / tinyfish.research (tool)
└─ wayback.first_capture (tool)
```

A typical claim produces about 30 observations: 6 TinySearch calls, 2 to 4 TinyFetch batches, around 10 Wayback lookups and 3 Gemini calls. Worker threads carry the trace context, so spans from the Wayback pool and the background TinyResearch run nest under the same trace. Tracing is off when the keys are missing, and a Langfuse error never stops a run (`tracing.py`).

---

## Run it

```bash
git clone https://github.com/dev0root6/doremon && cd doremon
uv venv .venv && uv pip install -p .venv -r requirements.txt   # or: python -m venv .venv && pip install -r requirements.txt
cp .env.example .env    # add TINYFISH_API_KEY, GEMINI_API_KEY, OPENROUTER_API_KEY
```

**Web UI**
```bash
.venv/bin/python server.py
# open http://127.0.0.1:8000
# demo link: http://127.0.0.1:8000/?claim=they%20brought%20us%20whole%20binders%20full%20of%20women
```

**CLI**
```bash
.venv/bin/python pipeline.py "We swallow eight spiders a year in our sleep"
.venv/bin/python pipeline.py "your claim" --research    # adds TinyResearch deep trace (paid)
```

### Environment

| Variable | Required | Purpose |
|---|---|---|
| `TINYFISH_API_KEY` | yes | TinySearch, TinyFetch, TinyResearch |
| `GEMINI_API_KEY` | yes | Google ADK agents |
| `OPENROUTER_API_KEY` | recommended | LLM fallback |
| `GEMINI_MODEL` | no | default `gemini-2.5-flash` |
| `OPENROUTER_MODEL` | no | default `google/gemini-3.5-flash-lite` |
| `TINYFISH_RESEARCH=1` | no | turn on deep trace by default |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` | no | send a trace of every run to Langfuse |
| `LANGFUSE_BASE_URL` | no | Langfuse region, e.g. `https://cloud.langfuse.com` (EU) or `https://us.cloud.langfuse.com` |

---

## Project layout

```
server.py      FastAPI: serves the UI, streams pipeline events (SSE)
pipeline.py    the six steps, Wayback pass, caching
agents.py      Google ADK agents + OpenRouter fallback
llm.py         pipeline-facing LLM steps with heuristic fallbacks
tf_client.py   TinyFish SDK: search, fetch (with retry), research
wayback.py     Wayback Machine first-capture lookup
verify.py      quote matching, word coverage, dates, number drift
tracing.py     Langfuse tracing (no-op without keys)
static/        web UI
cache/         cached runs for instant demo replay
demo/          58-second product demo video and screenshots
```

## Limitations and next steps
- Breaking news can take time to reach the search index, so same-day quotes may return "no original source found". Next: start from a pasted article link.
- Full mode (TinySet + TinyResearch) is built in but wasn't run during the event.
- The Gemini free tier allows 15 requests per minute; the OpenRouter fallback covers bursts.

## Credits
Built at the Reality Check buildathon by **NoClue × TinyFish**. Powered by [TinyFish](https://tinyfish.ai), Google ADK and Gemini, OpenRouter, Langfuse, and the Internet Archive's Wayback Machine.
