"""Load the relational copy of the StatsBomb events into PostgreSQL (bench schema).

    python -m etl.load_bench

The same 823k events are stored in MongoDB (documents) and here (typed columns +
JSONB), so benchmarks/run.py can compare both engines on identical data.
"""
from __future__ import annotations

import sys
import time

import psycopg

from app.config import ROOT, settings
from etl.load_postgres import copy_csv, run_sql_file


def main() -> int:
    t0 = time.perf_counter()
    with psycopg.connect(settings().pg_admin_db_dsn, autocommit=True) as conn:
        run_sql_file(conn, "10_bench.sql")
        conn.execute("TRUNCATE bench.sb_events, bench.sb_matches")
        n_m = copy_csv(conn, "bench_matches", ("bench", "sb_matches"))
        n_e = copy_csv(conn, "bench_events", ("bench", "sb_events"))
        t1 = time.perf_counter()
        run_sql_file(conn, "10b_bench_indexes.sql")
        t2 = time.perf_counter()
        run_sql_file(conn, "11_security.sql")        # re-apply grants to the (re)created bench tables
        size = conn.execute("SELECT pg_size_pretty(pg_total_relation_size('bench.sb_events'))").fetchone()[0]
    print(f"[bench] {n_m} matches, {n_e:,} events copied in {t1 - t0:.1f}s; indexes {t2 - t1:.1f}s; "
          f"table+indexes {size}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
