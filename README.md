# Doremon — trace any claim to its source

Paste a claim. Doremon finds every page that repeated it, traces it back to the earliest verified source, and flags where the wording was **rounded**, **changed** or **misquoted** — or says **no original source found**.

Built for the *Reality Check* buildathon (NoClue × TinyFish, Bangalore).

## Pipeline

1. **Split** — Google ADK agent (Gemini) breaks the claim into checkable statements (keeps original language).
2. **Ledger** — TinyFish Search (web + news) + TinyFish Fetch read every candidate page.
3. **Trace** — earliest verified page = origin. Optional TinyFish **TinyResearch** deep trace (`--research`).
4. **Verify** — plain Python: quote verbatim on page, enough claim overlap, dated. **Wayback Machine** confirms the wording in archived snapshots, dates undated pages, recovers dead links.
5. **Verdict** — rules for numbers/identical wording; ADK hop judge + verdict agent for the rest. OpenRouter fallback if Gemini fails.
6. **Show** — streaming timeline web UI.

## Run

```bash
uv venv .venv && uv pip install -p .venv -r requirements.txt
cp .env.example .env   # fill in keys
.venv/bin/python server.py          # http://127.0.0.1:8000
.venv/bin/python pipeline.py "your claim" [--research]   # CLI
```

Demo link: `http://127.0.0.1:8000/?claim=they%20brought%20us%20whole%20binders%20full%20of%20women`
Cached runs in `cache/` replay instantly.
