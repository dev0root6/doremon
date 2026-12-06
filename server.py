"""FastAPI server: serves the UI and streams pipeline progress as Server-Sent Events."""
import json
import time
from pathlib import Path

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, StreamingResponse

import pipeline

app = FastAPI(title="Doremon")
STATIC = Path(__file__).parent / "static"


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# demo pacing for recorded videos: seconds to wait BEFORE each cached event (stage, status)
DEMO_PACE = {("split", "done"): 5.5, ("ledger", "running"): 0.4, ("ledger", "done"): 4.5,
             ("verify", "running"): 0.4, ("verify", "done"): 6.5, ("trace", "done"): 0.5,
             ("verdict", "done"): 8.4}


@app.get("/api/check")
def check(claim: str = Query(..., min_length=3), fresh: bool = False, research: bool = False, demo: bool = False):
    def stream():
        try:
            for ev in pipeline.run(claim, fresh=fresh, research=research):
                if ev.get("cached"):
                    time.sleep(DEMO_PACE.get((ev["stage"], ev.get("status")), 0.1) if demo else 0.35)
                yield f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"
        except Exception as e:  # surface failures to the UI instead of a dead stream
            yield f"data: {json.dumps({'stage': 'error', 'message': str(e)[:300]})}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
