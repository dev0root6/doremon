"""TinyFish via the official Python SDK: search + fetch."""
from tinyfish import TinyFish

from tracing import observe

_client: TinyFish | None = None


def client() -> TinyFish:
    global _client
    if _client is None:
        _client = TinyFish()  # reads TINYFISH_API_KEY
    return _client


def _dump(x) -> dict:
    return x.model_dump() if hasattr(x, "model_dump") else dict(x)


@observe(name="tinyfish.search", as_type="tool")
def search(query: str, domain_type: str = "web") -> list[dict]:
    try:
        r = client().search.query(query, domain_type=None if domain_type == "web" else domain_type)
        return [_dump(x) for x in (_dump(r).get("results") or [])]
    except Exception as e:  # keep pipeline alive on search failure
        print("search error", query, e)
        return []


@observe(name="tinyfish.research", as_type="tool", capture_output=False)
def research_origin(claim: str) -> dict:
    """TinyResearch (paid): trace a claim to its earliest original source.
    Returns {research_run_id, status, report, citations, evidence:[{url,title,published_date,source_quality,claims}]}."""
    query = (
        f'Trace this claim to its ORIGINAL source: "{claim}". '
        "Find the earliest publication, study, speech, interview or post that first made it, quote its exact original "
        "wording and date, and list early articles that repeated it, noting any that rounded numbers, changed "
        "meaning or misquoted. If no original source exists, say so."
    )
    try:
        r = _dump(client().research.run(query=query, mode="deep"))
    except Exception as e:
        print("research error", e)
        return {"status": "FAILED", "error": str(e), "evidence": []}
    deep = r.get("deep_result") or {}
    quick = r.get("quick_result") or {}
    return {
        "research_run_id": r.get("research_run_id"),
        "status": r.get("status"),
        "report": deep.get("result") or quick.get("answer") or "",
        "citations": deep.get("citations") or quick.get("citations") or [],
        "evidence": r.get("evidence") or [],
    }


def fetch(urls: list[str]) -> tuple[list[dict], list[dict]]:
    """Return (results, errors). Max 10 URLs. Timed-out URLs are retried once (TinyFetch can be briefly slow)."""
    results, errors = _fetch_once(urls)
    retry = [e.get("url") for e in errors if "timeout" in str(e.get("error") or e.get("code") or "").lower()]
    if retry:
        r2, e2 = _fetch_once(retry)
        results += r2
        errors = [e for e in errors if e.get("url") not in retry] + e2
    return results, errors


@observe(name="tinyfish.fetch", as_type="tool", capture_output=False)
def _fetch_once(urls: list[str]) -> tuple[list[dict], list[dict]]:
    if not urls:
        return [], []
    try:
        r = _dump(client().fetch.get_contents(urls=urls[:10], format="markdown", per_url_timeout_ms=30000))
        return [_dump(x) for x in r.get("results") or []], [_dump(x) for x in r.get("errors") or []]
    except Exception as e:
        print("fetch error", e)
        return [], [{"url": u, "error": str(e)} for u in urls]
