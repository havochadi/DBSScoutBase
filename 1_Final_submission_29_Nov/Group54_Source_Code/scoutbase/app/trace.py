"""Per-request query trace ("Under the hood" panel).

Every SQL statement and MongoDB command executed while serving a request is
recorded with its text, parameters, duration and row count, and returned to the
browser next to the data - so the demo can show exactly which database did what.
"""
from __future__ import annotations

import contextvars
import json
import re
from typing import Any

_trace: contextvars.ContextVar[list | None] = contextvars.ContextVar("trace", default=None)


def start() -> None:
    _trace.set([])


def get() -> list:
    return _trace.get() or []


def _clean_sql(text: str) -> str:
    text = re.sub(r"--[^\n]*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def record(engine: str, label: str, text: Any, params: Any, ms: float, rows: int | None) -> None:
    items = _trace.get()
    if items is None:
        return
    if engine == "postgres":
        shown = _clean_sql(str(text))
    else:
        shown = json.dumps(text, default=str, ensure_ascii=False)
    if len(shown) > 6000:
        shown = shown[:6000] + " ..."
    items.append({
        "engine": engine, "label": label, "query": shown,
        "params": json.loads(json.dumps(params, default=str)) if params is not None else None,
        "ms": round(ms, 2), "rows": rows,
    })
