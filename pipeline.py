"""Claim -> verdict pipeline. `run(claim)` yields progress events (dicts).

TinyFish usage:
  - TinySearch (free)   : find pages repeating the claim (web + news)
  - TinyFetch  (free)   : read every candidate page for verbatim checks
  - TinyResearch (paid, opt-in via research=True / TINYFISH_RESEARCH=1):
        traces the claim back to its earliest / most primary source; every source it
        returns is re-fetched and verified like any other page.
"""
import hashlib
import json
import os
import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

load_dotenv()

import llm  # noqa: E402
import tf_client as tinyfish  # noqa: E402
import verify  # noqa: E402
from tracing import flush, observe, submit, trace_attrs, update_span  # noqa: E402
import wayback  # noqa: E402

CACHE = Path(__file__).parent / "cache"
CACHE.mkdir(exist_ok=True)
MIN_SCORE = float(os.environ.get("MIN_SCORE", 62))


def _publisher(url: str) -> str:
    return urlparse(url).netloc.removeprefix("www.")


def _check_pages(pages: list[dict], meta: dict[str, dict], statement: dict, claim: str, via: str):
    """Verify fetched pages. meta[url] carries search/research info (date, site_name, title, quality)."""
    kept, dropped = [], []
    for p in pages:
        url = p.get("url")
        m = meta.get(url, {})
        text = p.get("text") or ""
        title = p.get("title") or m.get("title") or ""

        def best(src: str):
            return max(verify.best_quote(src, statement["text"]), verify.best_quote(src, claim), key=lambda x: x[1])

        quote, score = best(text)  # prefer article body
        if score < MIN_SCORE and title:  # headline-only stories (breaking news)
            quote, score = best(title)
            text = title + "\n" + text
        date = verify.parse_date(p.get("published_date") or m.get("date"))
        reason = None
        if not text.strip():
            reason = "empty page"
        elif score < MIN_SCORE:
            reason = f"claim not found on page (best match {score})"
        elif max(verify.coverage(quote, statement["text"]), verify.coverage(quote, claim)) < 0.4:
            reason = "only partial overlap (e.g. name only)"
        elif not verify.quote_exists(quote, text):
            reason = "quote not verbatim on page"
        if reason:
            dropped.append({"url": url, "reason": reason, "via": via})
            continue
        kept.append({
            "url": p.get("final_url") or url,
            "publisher": m.get("site_name") or _publisher(url),
            "title": title,
            "date": date.date().isoformat() if date else None,
            "_ts": date.timestamp() if date else None,
            "date_source": "page" if date else None,
            "quote": quote,
            "match": score,
            "via": via,
            **({"source_quality": m["quality"]} if m.get("quality") else {}),
        })
    return kept, dropped


def _ledger(statement: dict, claim: str) -> tuple[list[dict], list[dict]]:
    """TinySearch + TinyFetch, return (kept mentions, dropped)."""
    hits: dict[str, dict] = {}
    for q in dict.fromkeys([claim, statement["query"]]):
        for dt in ("web", "news"):
            for r in tinyfish.search(q, dt):
                if r.get("url") and r["url"] not in hits:
                    hits[r["url"]] = r
    urls = list(hits)[:10]
    pages, errors = tinyfish.fetch(urls)
    dead = [{"url": e.get("url"), "reason": f"dead link: {e.get('error') or e.get('code')}", "via": "tinysearch"} for e in errors]
    kept, dropped = _check_pages(pages, hits, statement, claim, "tinysearch")
    return kept, dead + dropped, hits


def _wayback(kept: list[dict], dropped: list[dict], hits: dict, statement: dict, claim: str):
    """Wayback Machine pass:
      - every kept page: earliest archived capture; if the quote is verbatim in that snapshot,
        the claim provably existed then -> backdate to the capture (fixes missing / updated dates)
      - dead links: recover the page from its earliest snapshot and verify it like any other page
    Returns (kept, dropped, stats)."""
    dead_urls = [d["url"] for d in dropped if d.get("reason", "").startswith("dead link") and d.get("url")]
    targets = [m["url"] for m in kept] + dead_urls
    with ThreadPoolExecutor(4) as ex:  # the archive throttles bigger bursts
        futs = [submit(ex, wayback.first_capture, u) for u in targets]  # submit() keeps the Langfuse trace context
        caps = dict(zip(targets, [f.result() for f in futs]))
    snap_of = {c["snapshot"]: u for u, c in caps.items() if c}
    snaps = list(snap_of)
    pages = []
    for i in range(0, len(snaps), 10):  # TinyFetch reads archived copies too (free)
        got, _ = tinyfish.fetch(snaps[i:i + 10])
        pages += got
    text_of = {snap_of.get(p.get("url")): (p.get("text") or "") for p in pages if snap_of.get(p.get("url"))}

    archived = 0
    for m in kept:
        c = caps.get(m["url"])
        if not c or not verify.quote_exists(m["quote"], text_of.get(m["url"], "")):
            continue
        archived += 1
        m["archived"] = {"date": c["date"].date().isoformat(), "url": c["view"]}
        if m["_ts"] is None or c["date"].timestamp() < m["_ts"] - 86400:
            m["date"], m["_ts"], m["date_source"] = c["date"].date().isoformat(), c["date"].timestamp(), "wayback"

    recovered = []
    for u in dead_urls:
        c = caps.get(u)
        if not c or u not in text_of:
            continue
        page = {"url": u, "text": text_of[u], "published_date": None}
        meta = {u: {**hits.get(u, {}), "date": c["date"].strftime("%Y-%m-%dT%H:%M:%SZ")}}
        r_kept, _ = _check_pages([page], meta, statement, claim, "wayback")
        for m in r_kept:
            m["date_source"] = "wayback"
            m["archived"] = {"date": c["date"].date().isoformat(), "url": c["view"]}
        recovered += r_kept
    rec_urls = {m["url"] for m in recovered}
    dropped = [d for d in dropped if d.get("url") not in rec_urls]

    kept = kept + recovered
    undated = [m for m in kept if m["_ts"] is None]
    dropped += [{"url": m["url"], "reason": "no publication date (not in Wayback either)", "via": m["via"]} for m in undated]
    kept = sorted((m for m in kept if m["_ts"] is not None), key=lambda m: m["_ts"])
    stats = {"checked": len(targets), "archived": archived, "recovered": len(recovered),
             "backdated": sum(1 for m in kept if m.get("date_source") == "wayback")}
    return kept, dropped, stats


def _research_sources(evidence: list[dict], statement: dict, claim: str, skip: set[str]):
    """Fetch + verify TinyResearch sources (primary first)."""
    order = {"primary": 0, "secondary": 1, "low": 2}
    ev = sorted((e for e in evidence if e.get("url") and e["url"] not in skip),
                key=lambda e: order.get(e.get("source_quality"), 3))[:10]
    meta = {e["url"]: {"date": e.get("published_date"), "title": e.get("title"), "quality": e.get("source_quality")} for e in ev}
    pages, errors = tinyfish.fetch(list(meta))
    dead = [{"url": e.get("url"), "reason": f"dead link: {e.get('error') or e.get('code')}", "via": "tinyresearch"} for e in errors]
    kept, dropped = _check_pages(pages, meta, statement, claim, "tinyresearch")
    return kept, dead + dropped


def _label_all(original: str, versions: list[str]) -> list[dict]:
    """Rules first; everything rules can't decide goes to ONE ADK hop-judge call."""
    out, todo = [], []
    for i, v in enumerate(versions):
        lab, why = verify.compare(original, v)
        out.append({"label": lab, "why": why, "by": "rule"})
        if not lab:
            todo.append(i)
    for i, j in zip(todo, llm.judge_hops(original, [versions[i] for i in todo])):
        out[i] = {"label": j["label"], "why": j.get("why", ""), "by": j.get("_provider", "heuristic")}
    return out


def _run(claim: str, research: bool):
    """Generator of progress events (traced via _traced_run)."""
    pool = ThreadPoolExecutor(2)
    research_job = None
    if research:  # start the slow, paid deep research immediately; free steps run meanwhile
        research_job = submit(pool, tinyfish.research_origin, claim)
        yield {"stage": "trace", "status": "running", "detail": "TinyResearch started (background)"}

    yield {"stage": "split", "status": "running"}
    statements = llm.split_claim(claim)
    yield {"stage": "split", "status": "done", "statements": statements}

    for i, st in enumerate(statements):
        yield {"stage": "ledger", "status": "running", "statement": i, "query": st["query"]}
        kept, dropped, hits = _ledger(st, claim)
        yield {"stage": "ledger", "status": "done", "statement": i, "found": len(kept) + len(dropped)}

        if research_job:
            yield {"stage": "trace", "status": "running", "statement": i, "detail": "waiting for TinyResearch"}
            rr = research_job.result()
            r_kept, r_dropped = _research_sources(rr.get("evidence", []), st, claim, {m["url"] for m in kept})
            kept = kept + r_kept  # sorted after the Wayback pass
            dropped += r_dropped
            yield {"stage": "trace", "status": "research_done", "statement": i,
                   "research_run_id": rr.get("research_run_id"), "research_status": rr.get("status"),
                   "sources": len(rr.get("evidence", [])), "verified": len(r_kept),
                   "report": (rr.get("report") or "")[:1500]}

        yield {"stage": "verify", "status": "running", "statement": i, "detail": "Wayback Machine: checking archived copies"}
        kept, dropped, wb = _wayback(kept, dropped, hits, st, claim)
        yield {"stage": "verify", "status": "done", "statement": i, "kept": len(kept), "dropped": dropped, "wayback": wb}

        origin = kept[0] if kept else None
        if origin:
            yield {"stage": "trace", "status": "done", "statement": i, "origin": {k: v for k, v in origin.items() if k != "_ts"}}
            origin["label"], origin["why"], origin["by"] = "origin", "earliest verified source", "rule"
            labs = _label_all(origin["quote"], [m["quote"] for m in kept[1:]] + [claim])
            for m, lab in zip(kept[1:], labs):
                m.update(lab)
            origin["claim_label"] = labs[-1]["label"]
        else:
            yield {"stage": "trace", "status": "done", "statement": i, "origin": None}

        verdict = llm.final_verdict(st["text"], origin, kept)
        chain = [{k: v for k, v in m.items() if k != "_ts"} for m in kept]
        yield {"stage": "verdict", "status": "done", "statement": i, "text": st["text"], "chain": chain, **verdict}
    pool.shutdown(wait=False)
    yield {"stage": "done"}


@observe(name="trace_claim", as_type="chain", capture_output=False)
def _traced_run(claim: str, research: bool, emit) -> None:
    """Runs the whole pipeline inside ONE Langfuse trace (single thread, so spans nest correctly)."""
    update_span(input={"claim": claim, "research": research})
    verdicts = []
    with trace_attrs(trace_name="doremon: trace claim", tags=["doremon"]):
        for ev in _run(claim, research):
            if ev.get("stage") == "verdict":
                verdicts.append({"statement": ev.get("text"), "verdict": ev.get("verdict"),
                                 "origin": (ev.get("chain") or [{}])[0].get("url")})
            emit(ev)
    update_span(output=verdicts)


def run(claim: str, fresh: bool = False, research: bool | None = None):
    if research is None:
        research = os.environ.get("TINYFISH_RESEARCH") == "1"
    key = claim.strip().lower() + ("|research" if research else "")
    path = CACHE / (hashlib.sha1(key.encode()).hexdigest()[:16] + ".json")
    if path.exists() and not fresh:
        for ev in json.loads(path.read_text()):
            yield {**ev, "cached": True}
        return
    q: queue.Queue = queue.Queue()

    def worker():
        try:
            _traced_run(claim, research, q.put)
        except Exception as e:
            q.put({"stage": "error", "message": str(e)[:300]})
        finally:
            flush()
            q.put(None)

    threading.Thread(target=worker, daemon=True).start()
    events = []
    while (ev := q.get()) is not None:
        events.append(ev)
        yield ev
    if not any(e.get("stage") == "error" for e in events):
        path.write_text(json.dumps(events, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    import sys
    args = sys.argv[1:]
    use_research = "--research" in args
    text = " ".join(a for a in args if a != "--research") or "Humans only use 10 percent of their brain"
    for ev in run(text, fresh=True, research=use_research):
        print(json.dumps(ev, indent=1, ensure_ascii=False))
