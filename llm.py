"""Pipeline-facing LLM steps, backed by Google ADK agents. Falls back to heuristics on error/no key."""
from agents import hop_judge, run_json, splitter, verdict_judge
from tracing import observe

LABELS = {"matches", "rounded", "changed", "misquoted"}


@observe(name="split", as_type="agent")
def split_claim(claim: str) -> list[dict]:
    d = run_json(splitter, claim)
    try:
        st = [s for s in d["statements"] if s.get("text")][:2]
        if st:
            return st
    except Exception:
        pass
    return [{"text": claim, "query": claim}]


@observe(name="judge_hops", as_type="agent")
def judge_hops(original: str, versions: list[str]) -> list[dict]:
    """One ADK call labels every version against the original."""
    fallback = {"label": "changed", "why": "low wording overlap (heuristic)"}
    if not versions:
        return []
    body = "\n".join(f"[{i}] {v}" for i, v in enumerate(versions))
    d = run_json(hop_judge, f"ORIGINAL: {original}\nVERSIONS:\n{body}") or {}
    prov = d.get("_provider", "heuristic")
    by_id = {h.get("id"): {**h, "_provider": prov} for h in d.get("hops", []) if h.get("label") in LABELS}
    return [by_id.get(i, fallback) for i in range(len(versions))]


@observe(name="verdict", as_type="agent")
def final_verdict(claim: str, origin: dict | None, chain: list[dict]) -> dict:
    if not origin:
        return {"verdict": "no original source found",
                "summary": "No page repeating this claim survived verification."}
    lines = "\n".join(f"- {m['date'] or 'undated'} | {m['publisher']} | {m['label']} | \"{m['quote']}\"" for m in chain)
    d = run_json(
        verdict_judge,
        f"CLAIM: {claim}\nEARLIEST ({origin['publisher']}, {origin['date']}): \"{origin['quote']}\"\nCHAIN:\n{lines}",
    )
    if d and d.get("verdict"):
        return d
    return {"verdict": origin.get("claim_label", "changed"),
            "summary": f"Earliest verified wording: \"{origin['quote']}\" ({origin['publisher']})."}
