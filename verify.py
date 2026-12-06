"""Deterministic checks: quote extraction, quote existence, dates, number drift."""
import html
import re
from datetime import datetime, timezone

from rapidfuzz import fuzz

WORD_NUMS = {
    "half": 50.0, "quarter": 25.0, "third": 33.3, "majority": 50.0,
    "one in ten": 10.0, "one in five": 20.0, "one in four": 25.0, "one in three": 33.3,
    "two thirds": 66.7, "three quarters": 75.0, "ten": 10.0, "twenty": 20.0,
}


def norm(s: str) -> str:
    s = html.unescape(s)
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"[*_`#>\[\]]", "", s)  # strip markdown
    return re.sub(r"\s+", " ", s).strip().lower()


def sentences(text: str) -> list[str]:
    text = html.unescape(text)  # pages sometimes carry &#39; etc.
    text = re.sub(r"\]\([^)]*\)", "]", text)  # drop markdown link targets
    text = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))  # skip md headings
    parts = re.split(r"(?<=[.!?])\s+|\n+", text)
    return [p.strip() for p in parts if 15 <= len(p.strip()) <= 500]


def best_quote(text: str, statement: str) -> tuple[str, float]:
    best, score = "", 0.0
    for s in sentences(text):
        sc = 0.6 * fuzz.token_set_ratio(norm(s), norm(statement)) + 0.4 * fuzz.partial_ratio(norm(s), norm(statement))
        if sc > score:
            best, score = s, sc
    return best, round(score, 1)


def coverage(quote: str, claim: str) -> float:
    """Share of the claim's words (len > 2) that appear in the quote."""
    words = [w for w in re.split(r"[\s\-–—,.!?:;\"'()|]+", norm(claim)) if len(w) > 2]
    q = norm(quote)
    return sum(w in q for w in words) / len(words) if words else 0.0


def quote_exists(quote: str, text: str) -> bool:
    return bool(quote) and norm(quote) in norm(re.sub(r"\]\([^)]*\)", "]", text))


def numbers(s: str) -> list[float]:
    s2 = norm(s)
    out = [float(n.replace(",", "")) for n in re.findall(r"\d+(?:[.,]\d+)?", s2)]
    for w, v in WORD_NUMS.items():
        if re.search(rf"\b{w}\b", s2):
            out.append(v)
    return out


PCT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent|per cent)")


def key_numbers(s: str) -> list[float]:
    """Percent figures if any, else all numbers (incl. word numbers)."""
    pct = [float(x) for x in PCT.findall(norm(s))]
    return pct or numbers(s)


def parse_date(raw) -> datetime | None:
    if not raw:
        return None
    raw = str(raw).strip()
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d", "%b %d, %Y", "%B %d, %Y", "%d %b %Y"):
        try:
            d = datetime.strptime(raw[: len(datetime.now().strftime(fmt)) + 6] if "%z" in fmt else raw, fmt)
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        d = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def compare(original: str, version: str) -> tuple[str | None, str]:
    """Rule-based label. Returns (label or None if the LLM should decide, reason)."""
    a, b = key_numbers(original), key_numbers(version)
    sim = fuzz.token_set_ratio(norm(original), norm(version))
    if a and b and not set(a) & set(b):
        ka, kb = max(a), max(b)
        if ka != kb:
            rel = abs(ka - kb) / max(ka, kb)
            if rel <= 0.12:
                return "rounded", f"{ka:g} became {kb:g}"
            return "changed", f"{ka:g} became {kb:g}"
    if norm(original).strip(" .\"'") in norm(version) or norm(version).strip(" .\"'") in norm(original):
        return "matches", "identical wording"
    # anything short of identical goes to the ADK judge: one changed word inside a quote can be a misquote
    return None, f"{sim:.0f}% wording overlap"
