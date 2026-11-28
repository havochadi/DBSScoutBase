"""PostgreSQL -> MongoDB synchronisation through the transactional outbox (sync_outbox).

MongoDB holds data derived from PostgreSQL - player_docs and teammate_graph - and tm_id
references to PostgreSQL players (events, match lineups, player_match_stats, player_profiles,
scouting reports). Triggers queue every change in the same transaction as the change
(06_functions_triggers.sql); drain() applies the queue from committed PostgreSQL state:

  * a player with a market value gets the player_docs document rebuilt; one without loses it
    (the same rule as the initial load);
  * the player's teammate_graph node is rebuilt from teammate_links, or removed when no links remain;
  * a deleted player's tm_id references are cleared everywhere, and scouting reports about the
    player are KEPT with player.deleted_at set - synchronisation never deletes user-written content;
  * activity entries queued by the API are delivered to the capped activity_feed;
  * the changed players' AI valuations (ai_valuations) are re-scored with the trained model.

Every step is idempotent (replace/delete by _id; an activity entry's _id is its outbox id), so a
crash between the MongoDB writes and marking the rows processed only causes a harmless retry.
Connection errors are retried with back-off and do not count as attempts; a row that fails
MAX_ATTEMPTS times for any other reason is parked as "failed" and reported by status().

enqueue_all() is the full refresh: it queues every player, and the normal drain rebuilds the
derived collections in place and in queue order - so it is safe while the app is in use and
never drops a collection. The web process runs one Worker thread; `python -m etl.sync` runs
the same code on demand.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row
from pymongo import DeleteOne, MongoClient, ReplaceOne
from pymongo.errors import BulkWriteError, ConnectionFailure, PyMongoError

from app.config import settings
from mongo import derived

log = logging.getLogger("scoutbase.sync")
MAX_ATTEMPTS = 10
KEEP_PROCESSED = timedelta(days=7)
PENDING_SQL = "SELECT count(*) AS n FROM sync_outbox WHERE processed_at IS NULL AND attempts < %s"


def connect_pg() -> psycopg.Connection:
    return psycopg.connect(settings().pg_app_dsn, autocommit=True, row_factory=dict_row)


def connect_mongo() -> MongoClient:
    return MongoClient(settings().mongo_sync_uri, tz_aware=True, serverSelectionTimeoutMS=4000,
                       appname="scoutbase-sync")


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ applying changes
def sync_players(conn, mdb, ids: list[int], now: datetime) -> list[int]:
    """Make MongoDB's copies of these players match PostgreSQL. Returns the deleted ids."""
    docs = {r["doc"]["_id"]: derived.player_doc(r["doc"])
            for r in conn.execute(derived.PLAYER_DOCS_BY_ID_SQL, (ids,))}
    graph = {r["player_id"]: r for r in conn.execute(derived.GRAPH_BY_ID_SQL, {"ids": ids})}
    alive = {r["player_id"] for r in conn.execute("SELECT player_id FROM players WHERE player_id = ANY(%s)", (ids,))}
    mdb.player_docs.bulk_write([
        ReplaceOne({"_id": pid}, {**docs[pid], "synced_at": now}, upsert=True) if pid in docs
        else DeleteOne({"_id": pid}) for pid in ids], ordered=False)
    mdb.teammate_graph.bulk_write([
        ReplaceOne({"_id": pid}, {**derived.graph_doc(pid, graph[pid]["name"], graph[pid]["mates"]),
                                  "synced_at": now}, upsert=True) if pid in graph
        else DeleteOne({"_id": pid}) for pid in ids], ordered=False)
    gone = [pid for pid in ids if pid not in alive]
    if gone:
        clear_references(mdb, gone, now)
    return gone


def clear_references(mdb, gone: list[int], now: datetime) -> None:
    """Remove tm_id links to deleted players (the UI then falls back to the StatsBomb player
    page); keep scouting reports about them, marked with a tombstone."""
    mdb.events.update_many({"player.tm_id": {"$in": gone}}, {"$unset": {"player.tm_id": ""}})
    mdb.player_match_stats.update_many({"player.tm_id": {"$in": gone}}, {"$set": {"player.tm_id": None}})
    mdb.player_profiles.update_many({"tm_id": {"$in": gone}}, {"$set": {"tm_id": None}})
    for side in ("home", "away"):
        mdb.matches.update_many({f"{side}.lineup.tm_id": {"$in": gone}},
                                {"$set": {f"{side}.lineup.$[p].tm_id": None}},
                                array_filters=[{"p.tm_id": {"$in": gone}}])
    mdb.scouting_reports.update_many({"player.tm_id": {"$in": gone}, "player.deleted_at": {"$exists": False}},
                                     {"$set": {"player.deleted_at": now}})


def rescore(conn, ids: list[int]) -> None:
    """Refresh the AI valuations of changed players with the trained model (ml/model.py).
    Best-effort inside a savepoint: a scoring problem must never hold up synchronisation, and
    the valuation simply stays as it was until the next training run."""
    try:
        from ml import model
        with conn.transaction():
            model.rescore(conn, ids)
    except Exception:  # noqa: BLE001
        log.exception("sync: AI re-scoring failed for %d player(s)", len(ids))


def deliver_activity(mdb, rows: list[dict]) -> None:
    docs = [{"_id": r["outbox_id"], "ts": r["created_at"], **r["payload"]} for r in rows]
    try:
        mdb.activity_feed.insert_many(docs, ordered=False)
    except BulkWriteError as exc:          # duplicate _id: delivered by an earlier attempt
        if any(e.get("code") != 11000 for e in exc.details.get("writeErrors", [])):
            raise


def drain(conn, mdb, limit: int = 500) -> int:
    """Deliver one batch of pending outbox rows; returns how many were processed (0 = none left).
    Concurrent drainers do not collide (FOR UPDATE SKIP LOCKED)."""
    ids: list[int] = []
    try:
        with conn.transaction():
            # after a failed batch, go one row at a time so one bad row cannot hold up the rest
            retrying = conn.execute("SELECT 1 FROM sync_outbox WHERE processed_at IS NULL "
                                    "AND attempts BETWEEN 1 AND %s LIMIT 1", (MAX_ATTEMPTS - 1,)).fetchone()
            rows = conn.execute("""SELECT outbox_id, topic, entity_id, payload, created_at FROM sync_outbox
                                   WHERE processed_at IS NULL AND attempts < %s
                                   ORDER BY outbox_id LIMIT %s FOR UPDATE SKIP LOCKED""",
                                (MAX_ATTEMPTS, 1 if retrying else limit)).fetchall()
            if not rows:
                return 0
            ids = [r["outbox_id"] for r in rows]
            now = _now()
            players = sorted({r["entity_id"] for r in rows if r["topic"] == "player"})
            if players:
                sync_players(conn, mdb, players, now)
                rescore(conn, players)
            activity = [r for r in rows if r["topic"] == "activity"]
            if activity:
                deliver_activity(mdb, activity)
            conn.execute("UPDATE sync_outbox SET processed_at = now(), attempts = attempts + 1, last_error = NULL "
                         "WHERE outbox_id = ANY(%s)", (ids,))
        return len(ids)
    except (ConnectionFailure, psycopg.OperationalError):
        raise                                   # a database is unreachable: not the rows' fault
    except (PyMongoError, psycopg.Error) as exc:
        if ids:
            conn.execute("UPDATE sync_outbox SET attempts = attempts + 1, last_error = %s WHERE outbox_id = ANY(%s)",
                         (f"{type(exc).__name__}: {exc}"[:500], ids))
        raise


def purge(conn) -> int:
    return conn.execute("DELETE FROM sync_outbox WHERE processed_at < now() - %s", (KEEP_PROCESSED,)).rowcount


def enqueue_all(conn, mdb) -> int:
    """Full refresh: queue every player PostgreSQL has plus every player id MongoDB still
    refers to (so documents and references of deleted players are removed too)."""
    ids = {r["player_id"] for r in conn.execute("SELECT player_id FROM players")}
    ids |= set(mdb.player_docs.distinct("_id")) | set(mdb.teammate_graph.distinct("_id"))
    for coll, field in (("player_profiles", "tm_id"), ("events", "player.tm_id"),
                        ("scouting_reports", "player.tm_id")):
        ids |= {x for x in mdb[coll].distinct(field) if x is not None}
    conn.execute("INSERT INTO sync_outbox (topic, entity_id) SELECT 'player', unnest(%s::int[])", (sorted(ids),))
    return len(ids)


def drain_until_empty(conn, mdb, timeout: float = 600.0) -> int:
    """Drain in the calling thread until nothing is pending (waits for rows another drainer
    holds). Used by the CLI and the tests."""
    deadline, total = time.monotonic() + timeout, 0
    while True:
        while n := drain(conn, mdb):
            total += n
        if not conn.execute(PENDING_SQL, (MAX_ATTEMPTS,)).fetchone()["n"]:
            return total
        if time.monotonic() > deadline:
            raise TimeoutError("outbox rows still pending")
        time.sleep(0.05)


def status(db) -> dict:
    """Backlog of the synchronisation, for /api/meta: MongoDB's derived data is current when
    nothing is pending or failed."""
    row = db.one("""SELECT count(*) FILTER (WHERE processed_at IS NULL AND attempts < %(max)s) AS pending,
                           count(*) FILTER (WHERE processed_at IS NULL AND attempts >= %(max)s) AS failed,
                           ceil(extract(epoch FROM now() - min(created_at) FILTER (WHERE processed_at IS NULL)))::int
                               AS oldest_pending_s,
                           max(processed_at) AS last_delivery_at
                    FROM sync_outbox""", {"max": MAX_ATTEMPTS}, label="synchronisation backlog (sync_outbox)")
    row["current"] = not (row["pending"] or row["failed"])
    return row


# ------------------------------------------------------------------ background worker
class Worker(threading.Thread):
    """Drains the outbox whenever kicked (after each request that queued something) and
    every few seconds as a safety net; backs off while a database is unreachable."""

    def __init__(self, interval: float = 3.0):
        super().__init__(name="scoutbase-sync", daemon=True)
        self.interval = interval
        self._wake = threading.Event()
        self._halt = threading.Event()

    def kick(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._halt.set()
        self._wake.set()
        self.join(timeout=10)

    def run(self) -> None:
        conn, client, delay, purged = None, None, self.interval, 0.0
        while not self._halt.is_set():
            try:
                if conn is None or conn.closed:
                    conn = connect_pg()
                if client is None:
                    client = connect_mongo()
                mdb = client[settings().mongo_db]
                while not self._halt.is_set() and drain(conn, mdb):
                    pass
                if time.monotonic() - purged > 3600:
                    purge(conn)
                    purged = time.monotonic()
                delay = self.interval
            except (ConnectionFailure, psycopg.OperationalError) as exc:
                log.warning("sync: a database is unreachable (%s); retrying in %.0fs", exc, delay)
                if conn is not None and conn.broken:
                    conn = None
                delay = min(delay * 2, 60)
            except Exception:  # noqa: BLE001 - keep the worker alive; bad rows are parked after MAX_ATTEMPTS
                log.exception("sync: batch failed")
                delay = min(delay * 2, 60)
            self._wake.wait(delay)
            self._wake.clear()
        if conn is not None:
            conn.close()
        if client is not None:
            client.close()


_worker: Worker | None = None


def start() -> None:
    global _worker
    if settings().sync_worker and _worker is None:
        _worker = Worker()
        _worker.start()


def stop() -> None:
    global _worker
    if _worker is not None:
        _worker.stop()
        _worker = None


def kick() -> None:
    if _worker is not None:
        _worker.kick()
