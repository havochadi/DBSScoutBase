"""Synchronise MongoDB's derived data with PostgreSQL (see app/sync.py).

    python -m etl.sync            # deliver everything pending in the outbox, then exit
    python -m etl.sync --watch    # keep delivering (when the web app runs with SYNC_WORKER=0)
    python -m etl.sync --full     # rebuild player_docs, teammate_graph and tm_id references
                                  # in place - safe while the app runs; reports are kept
    python -m etl.sync --status   # show the backlog

Uses the least-privilege sync account (MONGO_SYNC_URI), like the worker in the web app.
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timezone

from app import sync
from app.config import settings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--watch", action="store_true", help="keep running")
    mode.add_argument("--full", action="store_true", help="re-derive everything from PostgreSQL")
    mode.add_argument("--status", action="store_true", help="show the outbox backlog and exit")
    args = ap.parse_args(argv)
    conn, client = sync.connect_pg(), sync.connect_mongo()
    mdb = client[settings().mongo_db]
    try:
        if args.status:
            row = conn.execute("""SELECT count(*) FILTER (WHERE processed_at IS NULL AND attempts < %(m)s) AS pending,
                                         count(*) FILTER (WHERE processed_at IS NULL AND attempts >= %(m)s) AS failed,
                                         max(processed_at) AS last_delivery_at FROM sync_outbox""",
                               {"m": sync.MAX_ATTEMPTS}).fetchone()
            full = mdb.sync_state.find_one({"_id": "full_refresh"})
            print(f"[sync] pending {row['pending']}, failed {row['failed']}, last delivery {row['last_delivery_at']}, "
                  f"last full refresh {full['at'] if full else 'never'}")
            return 0
        t0 = time.perf_counter()
        if args.full:
            queued = sync.enqueue_all(conn, mdb)
            print(f"[sync] queued {queued:,} players for a full refresh")
        n = sync.drain_until_empty(conn, mdb)
        if args.full:
            mdb.sync_state.replace_one({"_id": "full_refresh"},
                                       {"at": datetime.now(timezone.utc), "players": queued,
                                        "seconds": round(time.perf_counter() - t0, 1)}, upsert=True)
        print(f"[sync] delivered {n:,} outbox rows in {time.perf_counter() - t0:.1f}s")
        while args.watch:
            time.sleep(2)
            if n := sync.drain_until_empty(conn, mdb):
                print(f"[sync] delivered {n:,} outbox rows")
        return 0
    finally:
        conn.close()
        client.close()


if __name__ == "__main__":
    sys.exit(main())
