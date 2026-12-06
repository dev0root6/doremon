"""Langfuse tracing if keys present, else no-op."""
import os


def _noop(*_a, **_k):
    def deco(fn):
        return fn
    return deco


observe = _noop
if os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"):
    try:
        from langfuse import observe  # type: ignore  # noqa: F811
    except Exception as e:
        print("langfuse disabled:", e)
