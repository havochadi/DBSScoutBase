"""Benchmark Lab: run a SQL-vs-NoSQL workload live from the browser."""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.config import ROOT, settings
from app.db import Principal, mongo
from app.responses import ok
from app.security import current_user
from benchmarks import workloads as W

router = APIRouter(prefix="/api/bench", tags=["benchmarks"])
_ctx: W.Context | None = None
_lock = threading.Lock()          # one live benchmark at a time keeps timings clean


class RunIn(BaseModel):
    workload: str
    iterations: int = Field(20, ge=3, le=100)


def _context(pg_conn) -> W.Context:
    global _ctx
    if _ctx is None:
        _ctx = W.Context.build(pg_conn, mongo().db)
    return _ctx


@router.get("/workloads")
def workloads():
    return ok([{"key": w.key, "title": w.title, "category": w.category, "question": w.question,
                "sql": " ".join(w.sql.split()), "mql": w.mql, "default_iterations": min(w.iterations, 40)}
               for w in W.WORKLOADS])


@router.post("/run")
def run(body: RunIn, user: Principal = Depends(current_user)):
    w = W.BY_KEY.get(body.workload)
    if not w:
        raise HTTPException(404, "Unknown workload")
    if not _lock.acquire(blocking=False):
        raise HTTPException(429, "Another benchmark is running - try again in a moment")
    try:
        # a dedicated connection (least-privilege app role) so the web pool is unaffected
        with psycopg.connect(settings().pg_app_dsn, autocommit=True) as conn:
            result = W.run_read(w, conn, mongo().db, _context(conn), iterations=body.iterations)
    finally:
        _lock.release()
    doc = {"ts": datetime.now(timezone.utc), "user": user.username, "workload": w.key, "iterations": body.iterations,
           "postgres": result["postgres"], "mongodb": result["mongodb"], "winner": result["winner"],
           "speedup": result["speedup"]}
    mongo().write("benchmark_runs", "insert_one", doc, label="store run (flexible schema)")
    return ok({**result, "workload": w.key, "title": w.title})


@router.get("/history")
def history(workload: str | None = None):
    flt = {"workload": workload} if workload else {}
    rows = mongo().find("benchmark_runs", flt, {"_id": 0}, sort=[("ts", -1)], limit=30, label="recent live runs")
    agg = mongo().agg("benchmark_runs", [
        {"$group": {"_id": "$workload", "runs": {"$sum": 1},
                    "pg_median": {"$avg": "$postgres.median_ms"}, "mongo_median": {"$avg": "$mongodb.median_ms"},
                    "pg_wins": {"$sum": {"$cond": [{"$eq": ["$winner", "postgres"]}, 1, 0]}}}},
        {"$sort": {"_id": 1}}], label="averages per workload ($group)")
    return ok({"runs": rows, "summary": agg})


@router.get("/results")
def results():
    """Latest full CLI benchmark (python -m benchmarks.run)."""
    path = ROOT / "benchmarks" / "results" / "latest.json"
    if not path.exists():
        return ok(None)
    return ok(json.loads(path.read_text()))
