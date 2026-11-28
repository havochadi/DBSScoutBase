"""PostgreSQL -> MongoDB synchronisation through the transactional outbox, behaviour when a
database fails part-way, idempotent creation, and the privacy of the activity feed."""
from __future__ import annotations

import copy
import uuid

import psycopg
import pytest
from bson import ObjectId
from pymongo import MongoClient
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError

from app import db as dbmod
from app import sync
from app.config import settings
from tests.conftest import BARCELONA, REAL_MADRID, YAMAL, data

REPORT = {"overall": 7, "verdict": "Monitor", "summary": "Synchronisation test report, please ignore."}


@pytest.fixture
def no_worker():
    """Pause the web process's background sync worker, so a test decides when the outbox is drained."""
    sync.stop()
    yield
    sync.start()


@pytest.fixture
def pg_auto():
    conn = psycopg.connect(settings().pg_admin_db_dsn, autocommit=True)
    yield conn
    conn.close()


def _pending(conn) -> int:
    return conn.execute("SELECT count(*) FROM sync_outbox WHERE processed_at IS NULL").fetchone()[0]


# ------------------------------------------------------------------ derived documents follow PostgreSQL
def test_admin_changes_reach_player_docs(client, admin, make_player, mdb, synced):
    pid = make_player(value=7_000_000, club=BARCELONA)
    synced()
    doc = mdb.player_docs.find_one({"_id": pid})
    assert doc["market"]["current"] == 7_000_000 and doc["club"]["id"] == BARCELONA and doc["synced_at"]
    data(client.post("/api/admin/transfers", headers=admin, json={
        "player_id": pid, "to_club_id": REAL_MADRID, "transfer_date": "2025-10-01", "fee_eur": 3_000_000,
        "new_value_eur": 9_000_000}))
    synced()
    doc = mdb.player_docs.find_one({"_id": pid})
    assert doc["club"]["id"] == REAL_MADRID and doc["market"]["current"] == 9_000_000
    assert [(t["from"]["id"], t["to"]["id"]) for t in doc["transfers"]] == [(BARCELONA, REAL_MADRID)]


def test_deleted_player_keeps_reports_but_loses_derived_documents(client, admin, manager, make_player, mdb,
                                                                   synced):
    pid = make_player(value=7_000_000)
    rid = data(client.post("/api/reports", headers=manager, json={**REPORT, "player_id": pid}))["_id"]
    try:
        synced()
        assert mdb.player_docs.find_one({"_id": pid})
        data(client.delete(f"/api/admin/players/{pid}", headers=admin))
        synced()
        assert mdb.player_docs.find_one({"_id": pid}) is None
        report = mdb.scouting_reports.find_one({"_id": ObjectId(rid)})
        assert report["summary"] == REPORT["summary"] and report["player"]["deleted_at"]    # kept, tombstoned
    finally:
        mdb.scouting_reports.delete_one({"_id": ObjectId(rid)})


def test_deleted_player_references_are_cleared(pg_auto, mdb, synced):
    """tm_id links into MongoDB's event data for a player PostgreSQL no longer has are removed
    (a made-up id stands in for a deleted player, so no real data is touched)."""
    ghost = 987_654_321
    event = mdb.events.find_one({"type": "Pass"}, {"_id": 0})
    event.update(_id=f"pytest-{uuid.uuid4()}", idx=10_000_000 + uuid.uuid4().int % 1_000_000,
                 player={**event["player"], "tm_id": ghost})
    mdb.events.insert_one(event)
    mdb.player_profiles.insert_one({"_id": -ghost, "name": "ghost", "tm_id": ghost})
    try:
        pg_auto.execute("INSERT INTO sync_outbox (topic, entity_id) VALUES ('player', %s)", (ghost,))
        synced()
        assert "tm_id" not in mdb.events.find_one({"_id": event["_id"]})["player"]
        assert mdb.player_profiles.find_one({"_id": -ghost})["tm_id"] is None
    finally:
        mdb.events.delete_one({"_id": event["_id"]})
        mdb.player_profiles.delete_one({"_id": -ghost})


@pytest.mark.slow
def test_full_refresh_is_in_place_and_keeps_user_content(client, manager, pg_auto, mdb):
    rid = data(client.post("/api/reports", headers=manager, json={**REPORT, "player_id": YAMAL}))["_id"]
    try:
        before = {c: mdb[c].count_documents({}) for c in ("player_docs", "teammate_graph", "scouting_reports")}
        conn, mclient = sync.connect_pg(), sync.connect_mongo()
        try:
            sync.enqueue_all(conn, mclient[settings().mongo_db])
            sync.drain_until_empty(conn, mclient[settings().mongo_db])
        finally:
            conn.close()
            mclient.close()
        after = {c: mdb[c].count_documents({}) for c in before}
        assert after == before
        assert mdb.scouting_reports.find_one({"_id": ObjectId(rid)})["summary"] == REPORT["summary"]
    finally:
        mdb.scouting_reports.delete_one({"_id": ObjectId(rid)})


# ------------------------------------------------------------------ partial failures
def test_mongodb_outage_cannot_fail_a_committed_change(client, manager, pg_auto, mdb, no_worker, monkeypatch):
    def mongo_down(self, *args, **kw):
        raise ServerSelectionTimeoutError("simulated outage")

    monkeypatch.setattr(dbmod.Mongo, "write", mongo_down)
    name = f"pytest outage {uuid.uuid4().hex[:6]}"
    r = client.post("/api/plans", headers=manager, json={"name": name, "formation_id": 1, "budget_eur": 5_000_000,
                                                         "start_from_squad": False})
    monkeypatch.undo()
    sid = data(r)["plan_id"]                                   # 201: the change committed and says so
    try:
        oid = pg_auto.execute("SELECT max(outbox_id) FROM sync_outbox WHERE topic = 'activity' "
                              "AND payload -> 'details' ->> 'name' = %s", (name,)).fetchone()[0]
        assert oid, "the activity entry was queued in the same transaction"
        down = MongoClient("mongodb://127.0.0.1:1", serverSelectionTimeoutMS=200)
        conn = sync.connect_pg()
        try:
            with pytest.raises(ConnectionFailure):              # delivery fails while MongoDB is down ...
                sync.drain(conn, down[settings().mongo_db])
            row = conn.execute("SELECT processed_at, attempts FROM sync_outbox WHERE outbox_id = %s", (oid,)).fetchone()
            assert row["processed_at"] is None and row["attempts"] == 0   # ... is retried, not counted as bad
            mclient = sync.connect_mongo()
            sync.drain_until_empty(conn, mclient[settings().mongo_db])     # ... and succeeds once it is back
            entry = mdb.activity_feed.find_one({"_id": oid})
            assert entry["action"] == "plan-created" and entry["details"]["name"] == name
            # a crash after the MongoDB write but before marking the row delivered just retries it: no duplicate
            sync.deliver_activity(mclient[settings().mongo_db],
                                  [{"outbox_id": oid, "created_at": entry["ts"], "payload": {"action": "x",
                                                                                              "audience": "public"}}])
            assert mdb.activity_feed.count_documents({"_id": oid}) == 1
            mclient.close()
        finally:
            conn.close()
            down.close()
    finally:
        client.delete(f"/api/plans/{sid}", headers=manager)


def test_report_is_saved_even_if_its_activity_entry_fails(client, manager, mdb, monkeypatch):
    original = dbmod.Mongo.write

    def feed_down(self, coll, op, *args, **kw):
        if coll == "activity_feed":
            raise ServerSelectionTimeoutError("simulated outage")
        return original(self, coll, op, *args, **kw)

    monkeypatch.setattr(dbmod.Mongo, "write", feed_down)
    r = client.post("/api/reports", headers=manager, json={**REPORT, "player_id": YAMAL})
    monkeypatch.undo()
    rid = data(r)["_id"]
    try:
        assert mdb.scouting_reports.find_one({"_id": ObjectId(rid)})
    finally:
        mdb.scouting_reports.delete_one({"_id": ObjectId(rid)})


# ------------------------------------------------------------------ idempotent creation
def test_plan_creation_is_idempotent(client, manager, pg_auto):
    key = {"Idempotency-Key": f"pytest-{uuid.uuid4()}"}
    body = {"name": f"pytest idem {uuid.uuid4().hex[:6]}", "formation_id": 1, "budget_eur": 5_000_000,
            "start_from_squad": False}
    first = data(client.post("/api/plans", headers={**manager, **key}, json=body))
    retry = data(client.post("/api/plans", headers={**manager, **key}, json=body))
    try:
        assert first == retry
        assert pg_auto.execute("SELECT count(*) FROM transfer_plans WHERE name = %s", (body["name"],)).fetchone()[0] == 1
        other = client.post("/api/plans", headers={**manager, **key}, json={**body, "budget_eur": 6_000_000})
        assert other.status_code == 422
    finally:
        client.delete(f"/api/plans/{first['plan_id']}", headers=manager)


def test_player_creation_is_idempotent(client, admin):
    key = {"Idempotency-Key": f"pytest-{uuid.uuid4()}"}
    body = {"name": "Pytest Idempotent", "date_of_birth": "2001-01-01", "position": "Goalkeeper",
            "nationality_id": 1, "market_value_eur": 1_000_000}
    first = data(client.post("/api/admin/players", headers={**admin, **key}, json=body))
    try:
        assert data(client.post("/api/admin/players", headers={**admin, **key}, json=body)) == first
    finally:
        client.delete(f"/api/admin/players/{first['player_id']}", headers=admin)


# ------------------------------------------------------------------ activity feed privacy
def test_private_activity_is_not_public(client, manager, scout, synced):
    secret = f"pytest secret {uuid.uuid4().hex[:6]}"
    pid = data(client.post("/api/plans", headers=manager, json={"name": secret, "formation_id": 1, "budget_eur": 5_000_000,
                                                                "is_shared": False, "start_from_squad": False}))["plan_id"]
    try:
        synced()
        assert secret not in str(data(client.get("/api/activity?limit=50")))                 # anonymous
        assert secret not in str(data(client.get("/api/activity?limit=50", headers=scout)))  # a colleague
        assert secret in str(data(client.get("/api/activity?limit=50", headers=manager)))    # the owner
        assert all(a["audience"] == "public" for a in data(client.get("/api/activity?limit=50")))
    finally:
        client.delete(f"/api/plans/{pid}", headers=manager)


def test_club_activity_reaches_colleagues_only(client, manager, scout, rival, synced):
    name = f"pytest shared {uuid.uuid4().hex[:6]}"
    pid = data(client.post("/api/plans", headers=manager, json={"name": name, "formation_id": 1, "budget_eur": 5_000_000,
                                                                "start_from_squad": False}))["plan_id"]
    try:
        synced()
        assert name in str(data(client.get("/api/activity?limit=50", headers=scout)))       # same club
        assert name not in str(data(client.get("/api/activity?limit=50", headers=rival)))   # another club
        assert name not in str(data(client.get("/api/activity?limit=50")))                  # anonymous
    finally:
        client.delete(f"/api/plans/{pid}", headers=manager)


def test_logins_are_not_broadcast(client, synced):
    client.post("/api/auth/login", json={"username": "scout", "password": settings().demo_password})
    synced()
    assert not [a for a in data(client.get("/api/activity?limit=50")) if a["action"] == "login"]


def test_meta_reports_the_synchronisation_backlog(client, synced):
    synced()
    s = data(client.get("/api/meta"))["sync"]
    assert s["pending"] == 0 and s["failed"] == 0 and s["current"] is True
