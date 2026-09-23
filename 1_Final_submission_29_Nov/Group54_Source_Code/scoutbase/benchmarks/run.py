"""Run the full SQL-vs-NoSQL benchmark and render the report charts.

    python -m benchmarks.run                 # one full run (~2-3 minutes)
    python -m benchmarks.run --repeat 3      # median of 3 complete runs + run-to-run spread (report numbers)
    python -m benchmarks.run --quick         # fewer iterations (smoke test)

Outputs benchmarks/results/latest.json and benchmarks/results/*.png.
Methodology (see final report section 6):
  * identical data in both engines (823,553 StatsBomb events; 33,590 player profiles); every
    workload returns the same canonical result on both (tests/test_consistency.py)
  * equal CONFIGURED cache sizes (PostgreSQL shared_buffers = MongoDB WiredTiger cache) and a
    cache warm-up pass on both engines before any timing. Configured caches are not total
    memory: both engines also use the operating system's file cache, so the memory each one
    actually used is measured and recorded next to the configuration ("memory")
  * identical, seeded random parameters for both engines; 3 warm-up runs discarded; the two
    engines are interleaved per parameter in random order (latency) and alternate which goes
    first between runs (throughput)
  * client-side timing includes fetching every row/document into Python
  * latency = median and p95 over N runs; throughput = 8 closed-loop client processes
  * index ablation: planner forced to sequential scans (PostgreSQL enable_* = off)
    vs MongoDB hint({$natural: 1}) on the same queries
  * the player-profile workload compares live relational assembly with a precomputed
    document; what that document costs to build, store and refresh is measured too
    ("modelling_costs")
  * the exact server versions, settings, client drivers and machine are recorded
    ("environment"): results are only claimed for that configuration
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import random
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg
import pymongo
from pymongo import MongoClient

from app.config import ROOT, settings
from benchmarks import workloads as W
from mongo import derived

OUT = ROOT / "benchmarks" / "results"
PG_COLOR, MONGO_COLOR = "#2a78d6", "#eb6834"          # validated categorical slots 1 and 2 (light surface)
INK, INK2, MUTED, GRID, BASE, SURFACE = "#0b0b0b", "#52514e", "#898781", "#e1e0d9", "#c3c2b7", "#fcfcfb"
PG_SETTINGS = ("shared_buffers", "effective_cache_size", "work_mem", "maintenance_work_mem",
               "max_parallel_workers_per_gather", "jit", "synchronous_commit")


def _host_ram_gb() -> float | None:
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9, 1)
    except (ValueError, OSError, AttributeError):          # not POSIX
        pass
    if sys.platform == "win32":
        import ctypes

        class MemoryStatus(ctypes.Structure):
            _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                        ("avail", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                        ("page_avail", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                        ("virtual_avail", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
        status = MemoryStatus()
        status.length = ctypes.sizeof(MemoryStatus)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return round(status.total / 1e9, 1)
    return None


def _docker(*args: str) -> str | None:
    """Output of a docker CLI command, or None when the databases do not run in Docker."""
    try:
        out = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=30)
        return out.stdout.strip() if out.returncode == 0 else None
    except (OSError, subprocess.SubprocessError):
        return None


def environment(pg_conn, mdb) -> dict:
    status = mdb.command("serverStatus")
    env = {
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "python": platform.python_version(), "os": platform.platform(), "cpus": os.cpu_count(),
        "ram_gb": _host_ram_gb(),
        "drivers": {"psycopg": psycopg.__version__, "pymongo": pymongo.version},
        "postgres": pg_conn.execute("SHOW server_version").fetchone()[0],
        "mongodb": mdb.client.server_info()["version"],
        "pg_shared_buffers": pg_conn.execute("SHOW shared_buffers").fetchone()[0],
        "postgres_settings": {k: pg_conn.execute(f"SHOW {k}").fetchone()[0] for k in PG_SETTINGS},
        "mongodb_settings": {"storage_engine": status["storageEngine"]["name"],
                             "wiredtiger_cache_gb": round(status["wiredTiger"]["cache"]["maximum bytes configured"]
                                                          / 2**30, 2)},
    }
    info = _docker("info", "--format", "{{.ServerVersion}}|{{.NCPU}}|{{.MemTotal}}|{{.OperatingSystem}}")
    if info:
        version, ncpu, mem, system = info.split("|", 3)
        images = _docker("inspect", "--format", "{{.Name}}={{.Config.Image}}", "scoutbase-postgres", "scoutbase-mongo")
        env["docker"] = {"engine": version, "cpus": int(ncpu), "memory_gb": round(int(mem) / 1e9, 1), "os": system,
                         "images": dict(line.lstrip("/").split("=", 1) for line in (images or "").splitlines())}
    return env


def memory_usage(pg_conn, mdb) -> dict:
    """What the engines actually hold in memory after the run - not what was configured."""
    status = mdb.command("serverStatus")
    out = {"mongodb": {"resident_mb": status["mem"]["resident"],
                       "wiredtiger_cache_used_mb": round(status["wiredTiger"]["cache"]["bytes currently in the cache"]
                                                         / 1e6)}}
    try:
        pg_conn.execute("CREATE EXTENSION IF NOT EXISTS pg_buffercache")
        used = pg_conn.execute("SELECT count(relfilenode) * current_setting('block_size')::bigint "
                               "FROM pg_buffercache").fetchone()[0]
        out["postgres"] = {"shared_buffers_used_mb": round(used / 1e6)}
    except psycopg.Error:
        out["postgres"] = {}
    # container totals include each engine's share of the file cache it reads through
    stats = _docker("stats", "--no-stream", "--format", "{{.Name}}|{{.MemUsage}}")
    for line in (stats or "").splitlines():
        name, usage = line.split("|", 1)
        engine = {"scoutbase-postgres": "postgres", "scoutbase-mongo": "mongodb"}.get(name)
        if engine:
            out[engine]["container_memory"] = usage.split("/")[0].strip()
    return out


def modelling_costs(pg_conn, mdb, ctx) -> dict:
    """The profile workload reads a document precomputed from PostgreSQL. Its speed is bought
    with preprocessing, storage and the need to refresh it after every change - measured here
    by building the whole collection again into a scratch collection."""
    scratch = mdb.bench_player_docs
    scratch.drop()
    t, n, batch = time.perf_counter(), 0, []
    for (raw,) in pg_conn.execute(derived.PLAYER_DOC_SQL):
        batch.append(derived.player_doc(raw))
        if len(batch) == 5000:
            scratch.insert_many(batch, ordered=False)
            n, batch = n + len(batch), []
    if batch:
        scratch.insert_many(batch, ordered=False)
        n += len(batch)
    build_s = time.perf_counter() - t
    refresh = []
    for pid in ctx.player_ids[:200]:                     # one player's refresh after a change
        t = time.perf_counter()
        raw = pg_conn.execute(derived.PLAYER_DOC_ONE_SQL, (pid,)).fetchone()[0]
        scratch.replace_one({"_id": pid}, derived.player_doc(raw), upsert=True)
        refresh.append((time.perf_counter() - t) * 1000)
    scratch.drop()
    live = mdb.command("collStats", "player_docs")
    sources = pg_conn.execute("""SELECT sum(pg_total_relation_size(c))::bigint FROM unnest(ARRAY[
        'players', 'clubs', 'countries', 'player_citizenships', 'market_valuations', 'transfers', 'injuries'
        ]::regclass[]) AS c""").fetchone()[0]
    return {"player_docs": {"documents": n, "full_build_seconds": round(build_s, 1),
                            "data_mb": round(live["size"] / 1e6, 1), "storage_mb": round(live["storageSize"] / 1e6, 1),
                            "index_mb": round(live["totalIndexSize"] / 1e6, 1),
                            "refresh_one_player": W.summarise(refresh)},
            "relational_sources_mb": round(sources / 1e6, 1)}


def warm_caches(pg_conn, mdb) -> dict:
    """Load the benchmark data into each engine's own cache before timing anything, so the
    first workload is not penalised by cold disk reads (both engines get the same treatment:
    one full pass over the event data plus its indexes)."""
    t = time.perf_counter()
    try:
        pg_conn.execute("CREATE EXTENSION IF NOT EXISTS pg_prewarm")
        # every table (and its indexes) that a workload reads: the event copy plus the relational
        # tables behind the profile, graph and search workloads
        rels = [r[0] for r in pg_conn.execute("""
            WITH t AS (
                SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind = 'r' AND (n.nspname = 'bench' OR (n.nspname = 'public' AND (
                      c.relname IN ('players', 'clubs', 'countries', 'player_citizenships', 'transfers',
                                    'injuries', 'teammate_links', 'player_club_spells')
                      OR c.relname LIKE 'market_valuations_p%'))))
            SELECT oid::regclass::text FROM t
            UNION ALL
            SELECT i.indexrelid::regclass::text FROM pg_index i JOIN t ON t.oid = i.indrelid""")]
        pages = sum(pg_conn.execute("SELECT pg_prewarm(%s)", (r,)).fetchone()[0] for r in rels)
        pg_note = f"pg_prewarm: {pages:,} pages"
    except psycopg.Error:
        pg_conn.execute("SELECT count(*) FROM bench.sb_events")
        pg_note = "sequential scan"
    pg_s = time.perf_counter() - t
    t = time.perf_counter()
    for coll in ("events", "player_docs", "teammate_graph"):
        for _ in mdb[coll].find({}, {"_id": 1, "loc": 1}).batch_size(20000):
            pass
    return {"postgres": f"{pg_note} in {pg_s:.1f} s",
            "mongodb": f"full collection pass in {time.perf_counter() - t:.1f} s"}


def ablation(_pg_conn, mdb, ctx, iterations: int) -> dict:
    """Same queries with indexes vs forced full scans, on both engines.
    A fresh connection with auto-prepare disabled is used, because a cached prepared
    plan would otherwise survive the SET enable_* changes and hide the difference."""
    pg_conn = psycopg.connect(settings().pg_admin_db_dsn, autocommit=True, prepare_threshold=None)
    rnd = random.Random(5)
    out = {}
    cases = {
        "zone_shots": (W.SQL_ZONE_SHOTS, lambda p: {"type": "Shot", "loc.0": {"$gte": p[0], "$lte": p[1]},
                                                    "loc.1": {"$gte": p[2], "$lte": p[3]}}, lambda: W._box(rnd)),
        "match_events": (W.SQL_MATCH_EVENTS, lambda p: {"match_id": p}, lambda: rnd.choice(ctx.match_ids)),
    }
    for key, (sql, mfilter, gen) in cases.items():
        params = [gen() for _ in range(iterations)]
        res = {}
        for mode in ("indexed", "full_scan"):
            flag = "off" if mode == "full_scan" else "on"
            for opt in ("enable_indexscan", "enable_bitmapscan", "enable_indexonlyscan"):
                pg_conn.execute(f"SET {opt} = {flag}")
            lat = []
            for p in params:
                t = time.perf_counter()
                pg_conn.execute(sql, p if isinstance(p, tuple) else (p,)).fetchall()
                lat.append((time.perf_counter() - t) * 1000)
            res[f"postgres_{mode}"] = W.summarise(lat)
            lat = []
            for p in params:
                t = time.perf_counter()
                cur = mdb.events.find(mfilter(p))
                if mode == "full_scan":
                    cur = cur.hint([("$natural", 1)])
                list(cur)
                lat.append((time.perf_counter() - t) * 1000)
            res[f"mongodb_{mode}"] = W.summarise(lat)
        for opt in ("enable_indexscan", "enable_bitmapscan", "enable_indexonlyscan"):
            pg_conn.execute(f"SET {opt} = on")
        out[key] = res
    return out


def _mongo_plan(cursor) -> dict:
    ex = cursor.explain()
    stats = ex.get("executionStats", {})
    return {"winningPlan": ex["queryPlanner"]["winningPlan"],
            "totalKeysExamined": stats.get("totalKeysExamined"),
            "totalDocsExamined": stats.get("totalDocsExamined"),
            "nReturned": stats.get("nReturned"),
            "executionTimeMillis": stats.get("executionTimeMillis")}


def explain_plans(pg_conn, mdb) -> dict:
    """Plans for the penalty-box rectangle (x 102-120, y 18-62) and two PostgreSQL-only features."""
    def pg(sql, params=None):
        return "\n".join(r[0] for r in pg_conn.execute("EXPLAIN (ANALYZE, COSTS OFF, TIMING OFF) " + sql, params))
    box = (102, 120, 18, 62)
    plans = {
        "pg_zone_shots": pg(W.SQL_ZONE_SHOTS, box),
        "pg_zone_spatial": pg(W.SQL_ZONE_SPATIAL, (box[0], box[2], box[1], box[3])),
        "pg_name_search": pg(W.SQL_NAME_SEARCH, ("bapp",)),
        "pg_partition_pruning": pg("SELECT count(*) FROM market_valuations WHERE valuation_date >= DATE '2025-01-01'"),
        "mongo_zone_shots": _mongo_plan(mdb.events.find(
            {"type": "Shot", "loc.0": {"$gte": box[0], "$lte": box[1]}, "loc.1": {"$gte": box[2], "$lte": box[3]}})),
        "mongo_zone_spatial": _mongo_plan(mdb.events.find(
            {"loc": {"$geoWithin": {"$box": [[box[0], box[2]], [box[1], box[3]]]}}, "type": "Shot"}).hint("loc_2d_type")),
    }
    return plans


# ------------------------------------------------------------------ charts
def _style(ax, grid_axis="x"):
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(BASE)
    ax.tick_params(colors=MUTED, labelsize=9, length=0)
    ax.grid(axis=grid_axis, color=GRID, linewidth=0.8, linestyle="-")
    ax.set_axisbelow(True)


def chart_grouped(labels: list[str], pg: list[float], mg: list[float], xlabel: str, path: Path,
                  log: bool = False, fmt=None, pg_label="PostgreSQL", mg_label="MongoDB"):
    """Horizontal grouped bars: one row per workload, PostgreSQL bar above MongoDB bar."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fmt = fmt or (lambda v: f"{v:,.2f} ms" if v < 10 else f"{v:,.0f} ms")
    fig, ax = plt.subplots(figsize=(8.6, 0.62 * len(labels) + 1.5), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    _style(ax)
    ys = range(len(labels))
    h = 0.34
    ax.barh([y - h / 2 - 0.02 for y in ys], pg, height=h, color=PG_COLOR, label=pg_label, zorder=2)
    ax.barh([y + h / 2 + 0.02 for y in ys], mg, height=h, color=MONGO_COLOR, label=mg_label, zorder=2)
    if log:
        ax.set_xscale("log")
        ax.set_xlim(min(pg + mg) * 0.5, max(pg + mg) * 6)
        pad = lambda v: v * 1.12
    else:
        ax.set_xlim(0, max(pg + mg) * 1.16)
        pad = lambda v: v + max(pg + mg) * 0.012
    for y, a, b in zip(ys, pg, mg):
        ax.text(pad(a), y - h / 2 - 0.02, fmt(a), va="center", fontsize=8, color=INK2)
        ax.text(pad(b), y + h / 2 + 0.02, fmt(b), va="center", fontsize=8, color=INK2)
    ax.set_yticks(list(ys), labels, color=INK, fontsize=9)
    ax.invert_yaxis()
    ax.set_xlabel(xlabel, color=INK2, fontsize=9)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2, frameon=False, fontsize=9, labelcolor=INK)
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def chart_latency(results: dict, path: Path, env: dict):
    keys = [k for k in results if k in W.BY_KEY]
    chart_grouped([W.BY_KEY[k].title for k in keys],
                  [results[k]["postgres"]["median_ms"] for k in keys],
                  [results[k]["mongodb"]["median_ms"] for k in keys],
                  "Median latency per operation (ms, log scale) - lower is faster", path, log=True,
                  pg_label=f"PostgreSQL {env['postgres'].split()[0]}", mg_label=f"MongoDB {env['mongodb']}")


def chart_pairs(title_x: str, rows: list[tuple[str, float, str]], path: Path, fmt="{:,.0f}"):
    """Single-measure horizontal bars; bar colour = engine (legend given by the labels' engine names)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    fig, ax = plt.subplots(figsize=(8.6, 0.55 * len(rows) + 1.3), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    _style(ax)
    ys = range(len(rows))
    vals = [r[1] for r in rows]
    ax.barh(list(ys), vals, height=0.5, color=[PG_COLOR if r[2] == "pg" else MONGO_COLOR for r in rows], zorder=2)
    for y, v in zip(ys, vals):
        ax.text(v + max(vals) * 0.01, y, fmt.format(v), va="center", fontsize=8.5, color=INK2)
    ax.set_yticks(list(ys), [r[0] for r in rows], color=INK, fontsize=9)
    ax.invert_yaxis()
    ax.set_xlim(0, max(vals) * 1.18)
    ax.set_xlabel(title_x, color=INK2, fontsize=9)
    ax.legend(handles=[Patch(color=PG_COLOR, label="PostgreSQL"), Patch(color=MONGO_COLOR, label="MongoDB")],
              loc="lower left", bbox_to_anchor=(0, 1.0), ncol=2, frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def chart_speedup(results: dict, path: Path):
    """Compact summary for the report: how many times faster the winning engine was, per workload.
    Bars grow towards the winner (right = PostgreSQL, left = MongoDB) on a log scale around 1x."""
    import math

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    keys = [k for k in results if k in W.BY_KEY]
    ratio = [results[k]["mongodb"]["median_ms"] / results[k]["postgres"]["median_ms"] for k in keys]  # >1: PG faster
    fig, ax = plt.subplots(figsize=(8.6, 0.36 * len(keys) + 1.0), dpi=220)
    fig.patch.set_facecolor(SURFACE)
    _style(ax)
    ys = list(range(len(keys)))
    vals = [math.log10(r) for r in ratio]
    ax.barh(ys, vals, height=0.62, color=[PG_COLOR if v > 0 else MONGO_COLOR for v in vals], zorder=2)
    ax.axvline(0, color=INK2, linewidth=1, zorder=3)
    for y, v, r in zip(ys, vals, ratio):
        if max(r, 1 / r) < 1.10:                       # within 10%: call it a tie rather than a win
            label = "tie (within 10%)"
        else:
            label = f"PostgreSQL {r:.1f}x" if r >= 1 else f"MongoDB {1 / r:.1f}x"
        ax.text(v + (0.03 if v >= 0 else -0.03), y, label, va="center", ha="left" if v >= 0 else "right",
                fontsize=8, color=INK2)
    ax.set_yticks(ys, [W.BY_KEY[k].title for k in keys], color=INK, fontsize=8.5)
    ax.invert_yaxis()
    lim = max(abs(v) for v in vals) + 0.55
    ax.set_xlim(-lim, lim)
    ticks = [t for t in (-1, -math.log10(3), 0, math.log10(3), 1) if abs(t) <= lim]
    ax.set_xticks(ticks, [f"{10 ** abs(t):.0f}x" if t else "1x (tie)" for t in ticks])
    ax.set_xlabel("<- MongoDB faster          median latency ratio (log scale)          PostgreSQL faster ->",
                  color=INK2, fontsize=8.5)
    fig.tight_layout()
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def render_charts(res: dict) -> None:
    chart_latency(res["reads"], OUT / "latency.png", res["environment"])
    chart_speedup(res["reads"], OUT / "speedup.png")
    tp = res["throughput"]
    clients = next(iter(tp.values()))["postgres"].get("clients", 8)
    chart_grouped([W.BY_KEY[k].title for k in tp], [tp[k]["postgres"]["ops_per_sec"] for k in tp],
                  [tp[k]["mongodb"]["ops_per_sec"] for k in tp],
                  f"Operations per second with {clients} concurrent client processes - higher is better",
                  OUT / "throughput.png", fmt=lambda v: f"{v:,.0f}")
    wr = res["bulk_insert"]
    chart_pairs(f"Rows inserted per second ({wr['postgres_copy']['rows']:,} events) - higher is better",
                [("PostgreSQL COPY", wr["postgres_copy"]["rows_per_sec"], "pg"),
                 ("PostgreSQL batched INSERT", wr["postgres_insert"]["rows_per_sec"], "pg"),
                 ("MongoDB insert_many", wr["mongodb_insert_many"]["rows_per_sec"], "mg")], OUT / "writes.png")
    up = res["point_updates"]
    chart_pairs("Single-row updates per second (commit/acknowledge each) - higher is better",
                [("PostgreSQL, synchronous_commit=on (fsync)", up["postgres_durable"]["ops_per_sec"], "pg"),
                 ("PostgreSQL, synchronous_commit=off", up["postgres_async_commit"]["ops_per_sec"], "pg"),
                 ("MongoDB, w:1 j:true (journaled)", up["mongodb_journaled"]["ops_per_sec"], "mg"),
                 ("MongoDB, w:1 (default)", up["mongodb_default"]["ops_per_sec"], "mg")], OUT / "updates.png")
    ab = res["index_ablation"]
    chart_grouped([W.BY_KEY[k].title for k in ab],
                  [v["postgres_full_scan"]["median_ms"] / v["postgres_indexed"]["median_ms"] for v in ab.values()],
                  [v["mongodb_full_scan"]["median_ms"] / v["mongodb_indexed"]["median_ms"] for v in ab.values()],
                  "Speed-up from indexing (full-scan latency / indexed latency) - higher is better",
                  OUT / "index_speedup.png", fmt=lambda v: f"{v:,.1f}x")


def measure_once(pg_conn, mdb, ctx, s, quick: bool, run_no: int) -> dict:
    """One complete pass over every read workload, the throughput tests and the write tests."""
    scale = 0.25 if quick else 1.0
    res = {"reads": {}, "throughput": {}}
    print(f"[bench] run {run_no}: latency")
    for w in W.WORKLOADS:
        r = W.run_read(w, pg_conn, mdb, ctx, iterations=max(5, int(w.iterations * scale)), seed=7 + run_no)
        res["reads"][w.key] = r
        print(f"   {w.title:<36s} PG {r['postgres']['median_ms']:9.2f} ms   Mongo {r['mongodb']['median_ms']:9.2f} ms"
              f"   -> {r['winner']} x{r['speedup']}")
    order = ("postgres", "mongodb") if run_no % 2 else ("mongodb", "postgres")   # alternate who goes first
    print(f"[bench] run {run_no}: throughput (8 client processes, {order[0]} first)")
    for key in ("profile_read", "zone_shots", "pass_network", "graph_2hop"):
        t = W.run_throughput(W.BY_KEY[key], s.pg_admin_db_dsn, s.mongo_admin_uri, s.mongo_db, ctx,
                             clients=8, seconds=2.0 if quick else 5.0, order=order)
        res["throughput"][key] = t
        print(f"   {key:<16s} PG {t['postgres']['ops_per_sec']:8.1f} ops/s   Mongo {t['mongodb']['ops_per_sec']:8.1f} ops/s")
    print(f"[bench] run {run_no}: writes")
    docs = W.sample_events(mdb, 10000 if quick else 50000)
    wconn = psycopg.connect(s.pg_admin_db_dsn)
    try:
        res["bulk_insert"] = W.run_bulk_insert(wconn, mdb, docs)
        print("   " + json.dumps({k: v["rows_per_sec"] for k, v in res["bulk_insert"].items()}))
        res["point_updates"] = W.run_point_updates(wconn, mdb, [d["_id"] for d in docs], ops=250 if quick else 1000)
        print("   " + json.dumps({k: v["ops_per_sec"] for k, v in res["point_updates"].items()}))
        wconn.execute("TRUNCATE bench.write_test")
        wconn.commit()
    finally:
        wconn.close()
        mdb.bench_writes.drop()
    return res


def _med(values):
    return round(statistics.median(values), 3)


def _spread(values) -> float:
    """Run-to-run variation: (max - min) / median, in percent."""
    m = statistics.median(values)
    return round(100 * (max(values) - min(values)) / m, 1) if m else 0.0


def aggregate(runs: list[dict]) -> dict:
    """Median of the per-run results; the per-run values and their spread are kept for the report."""
    if len(runs) == 1:
        return runs[0]
    out = {"reads": {}, "throughput": {}, "bulk_insert": {}, "point_updates": {}}
    for key in runs[0]["reads"]:
        agg = {}
        for eng in ("postgres", "mongodb"):
            per_run = [r["reads"][key][eng] for r in runs]
            agg[eng] = {f: _med([x[f] for x in per_run]) for f in per_run[0] if f != "n"}
            agg[eng]["n"] = sum(x["n"] for x in per_run)
            agg[eng]["runs_median_ms"] = [x["median_ms"] for x in per_run]
            agg[eng]["spread_pct"] = _spread(agg[eng]["runs_median_ms"])
        fast = min(("postgres", "mongodb"), key=lambda e: agg[e]["median_ms"])
        slow = "mongodb" if fast == "postgres" else "postgres"
        agg["winner"] = fast
        agg["speedup"] = round(agg[slow]["median_ms"] / max(agg[fast]["median_ms"], 1e-6), 2)
        agg["consistent_winner"] = all(r["reads"][key]["winner"] == fast for r in runs)
        out["reads"][key] = agg
    for key in runs[0]["throughput"]:
        out["throughput"][key] = {}
        for eng in ("postgres", "mongodb"):
            vals = [r["throughput"][key][eng]["ops_per_sec"] for r in runs]
            out["throughput"][key][eng] = {**runs[0]["throughput"][key][eng], "ops_per_sec": _med(vals),
                                           "runs": vals, "spread_pct": _spread(vals)}
    for section, metric in (("bulk_insert", "rows_per_sec"), ("point_updates", "ops_per_sec")):
        for key in runs[0][section]:
            vals = [r[section][key][metric] for r in runs]
            row = {**runs[0][section][key], metric: round(statistics.median(vals)), "runs": vals,
                   "spread_pct": _spread(vals)}
            if "median_ms" in row:
                row["median_ms"] = _med([r[section][key]["median_ms"] for r in runs])
            out[section][key] = row
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--quick", action="store_true", help="fewer iterations (smoke test)")
    ap.add_argument("--repeat", type=int, default=1, help="complete runs to aggregate (median of runs)")
    ap.add_argument("--charts-only", action="store_true", help="re-render charts from latest.json")
    args = ap.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    if args.charts_only:
        render_charts(json.loads((OUT / "latest.json").read_text()))
        return 0
    s = settings()
    pg_conn = psycopg.connect(s.pg_admin_db_dsn, autocommit=True)
    mdb = MongoClient(s.mongo_admin_uri)[s.mongo_db]
    ctx = W.Context.build(pg_conn, mdb)
    env = environment(pg_conn, mdb)
    print(f"[bench] PostgreSQL {env['postgres']} vs MongoDB {env['mongodb']}")
    env["warmup"] = warm_caches(pg_conn, mdb)
    env["mongo_cache_gb"] = round(
        mdb.command("serverStatus")["wiredTiger"]["cache"]["maximum bytes configured"] / 2**30, 2)
    env["repeats"] = args.repeat
    print(f"[bench] caches warmed: {env['warmup']}")
    runs = [measure_once(pg_conn, mdb, ctx, s, args.quick, i + 1) for i in range(max(1, args.repeat))]
    res = {"environment": env, **aggregate(runs)}
    res["workloads"] = {w.key: {"title": w.title, "category": w.category, "question": w.question,
                                "sql": " ".join(w.sql.split()), "mql": w.mql} for w in W.WORKLOADS}
    print("[bench] index ablation ...")
    res["index_ablation"] = ablation(pg_conn, mdb, ctx, iterations=10 if args.quick else 25)
    for k, v in res["index_ablation"].items():
        print(f"   {k:<14s} PG {v['postgres_indexed']['median_ms']:.2f} -> {v['postgres_full_scan']['median_ms']:.2f} ms"
              f" | Mongo {v['mongodb_indexed']['median_ms']:.2f} -> {v['mongodb_full_scan']['median_ms']:.2f} ms")
    res["storage"] = W.storage(pg_conn, mdb)
    res["plans"] = explain_plans(pg_conn, mdb)
    print("[bench] modelling costs of the precomputed player documents ...")
    res["modelling_costs"] = modelling_costs(pg_conn, mdb, ctx)
    res["memory"] = memory_usage(pg_conn, mdb)
    print(f"   {json.dumps(res['modelling_costs']['player_docs'], default=str)[:200]}")
    print(f"   memory actually used: {json.dumps(res['memory'])}")
    (OUT / "latest.json").write_text(json.dumps(res, indent=1, default=str))
    render_charts(res)
    if args.repeat > 1:
        print("[bench] median of", args.repeat, "runs:")
        for k, r in res["reads"].items():
            print(f"   {k:<14s} PG {r['postgres']['median_ms']:8.2f} ms (±{r['postgres']['spread_pct']}%)  "
                  f"Mongo {r['mongodb']['median_ms']:8.2f} ms (±{r['mongodb']['spread_pct']}%)  -> {r['winner']} "
                  f"x{r['speedup']}{'' if r['consistent_winner'] else '  (winner changed between runs)'}")
    print(f"[bench] results -> {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
