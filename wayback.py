"""Wayback Machine (Internet Archive) helpers: first capture date + snapshot URL."""
import time
from datetime import datetime, timezone

import httpx

from tracing import observe

CDX = "https://web.archive.org/cdx/search/cdx"
UA = {"User-Agent": "doremon-claim-tracer/0.1"}


@observe(name="wayback.first_capture", as_type="tool")
def first_capture(url: str, retries: int = 2) -> dict | None:
    """Earliest capture via the CDX API; when the archive throttles CDX (connection refused / 429),
    fall back to the Availability API (snapshot closest to 2000 = earliest capture)."""
    for attempt in range(retries):
        try:
            return _first_capture(url)
        except (httpx.TransportError, httpx.HTTPStatusError):
            time.sleep(1.0 * (attempt + 1))
    try:
        return _available(url)
    except Exception as e:
        print("wayback error", url[:90], str(e)[:80])
        return None


def _snap(ts: str, original: str) -> dict:
    return {
        "date": datetime.strptime(ts, "%Y%m%d%H%M%S").replace(tzinfo=timezone.utc),
        "timestamp": ts,
        "snapshot": f"https://web.archive.org/web/{ts}id_/{original}",  # id_ = raw page, no toolbar
        "view": f"https://web.archive.org/web/{ts}/{original}",
    }


def _available(url: str) -> dict | None:
    r = httpx.get("https://archive.org/wayback/available", params={"url": url, "timestamp": "20000101"},
                  headers=UA, timeout=20)
    c = r.json().get("archived_snapshots", {}).get("closest") or {}
    if not c.get("available") or str(c.get("status", "200")) != "200":
        return None
    return _snap(c["timestamp"], url)


def _first_capture(url: str) -> dict | None:
    """Earliest successful (HTTP 200) capture of `url`.
    Returns {"date": datetime, "timestamp": "YYYYmmddHHMMSS", "snapshot": archive URL} or None."""
    r = httpx.get(
        CDX,
        params={"url": url, "output": "json", "limit": 1, "fl": "timestamp,original", "filter": "statuscode:200"},
        headers=UA, timeout=20, follow_redirects=True,
    )
    if r.status_code in (429, 503):
        r.raise_for_status()
    rows = r.json() if r.status_code == 200 and r.text.strip() else []
    if len(rows) < 2:  # first row is the header
        return None
    return _snap(rows[1][0], rows[1][1])
