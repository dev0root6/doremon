"""Langfuse tracing. Active only when LANGFUSE_PUBLIC_KEY + LANGFUSE_SECRET_KEY are set; otherwise every helper is a no-op.

One trace per claim:
  trace_claim (chain)
    ├─ split / judge_hops / verdict (agent) ─ gemini call (generation, model + provider)
    ├─ tinyfish.search / tinyfish.fetch / tinyfish.research (tool)
    └─ wayback.first_capture (tool)
"""
import contextlib
import contextvars
import os

ENABLED = bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))
_observe = None
if ENABLED:
    try:
        from langfuse import get_client
        from langfuse import observe as _observe
    except Exception as e:  # never let tracing break the pipeline
        print("langfuse disabled:", e)
        ENABLED = False


def observe(*args, **kwargs):
    if ENABLED:
        return _observe(*args, **kwargs)
    if args and callable(args[0]):
        return args[0]
    return lambda fn: fn


def _safe(method: str, **kw):
    if not ENABLED:
        return
    try:
        getattr(get_client(), method)(**kw)
    except Exception as e:
        print("langfuse:", method, str(e)[:100])


def update_generation(**kw):
    _safe("update_current_generation", **kw)


def update_span(**kw):
    """Set input/output on the current span; on the root span this is the trace's input/output."""
    _safe("update_current_span", **kw)


def trace_attrs(**kw):
    """Context manager: trace name/tags/session for every span opened inside it (no-op when disabled)."""
    if ENABLED:
        try:
            from langfuse import propagate_attributes
            return propagate_attributes(**kw)
        except Exception as e:
            print("langfuse: propagate_attributes", str(e)[:100])
    return contextlib.nullcontext()


def flush():
    _safe("flush")


def submit(executor, fn, *args):
    """ThreadPoolExecutor.submit that keeps the current trace context (so worker spans nest)."""
    ctx = contextvars.copy_context()
    return executor.submit(ctx.run, fn, *args)
