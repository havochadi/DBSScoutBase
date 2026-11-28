"""Shared fixtures for the Scoutbase test-suite.

The tests run against the real databases created by `python -m etl.setup_all`
(PostgreSQL + MongoDB must be running). Every test that writes data either
works inside a transaction that is rolled back, or deletes what it created.

    python -m pytest -q            # whole suite (~30 s)
    python -m pytest -q -k plans   # one area
"""
from __future__ import annotations

import uuid

import psycopg
import pytest
from fastapi.testclient import TestClient
from pymongo import MongoClient

from app.config import settings
from app.main import app

HAALAND, MBAPPE, YAMAL, RONALDO = 418560, 342229, 937958, 8198
BARCELONA, REAL_MADRID, MAN_CITY = 131, 418, 281
NEWCASTLE, ASTON_VILLA = 762, 405          # the demo clubs: manager + scout, and rival


def pytest_configure(config):
    config.addinivalue_line("markers", "slow: long-running checks (skipped with -m 'not slow')")


@pytest.fixture(scope="session")
def client():
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, username: str) -> dict:
    r = client.post("/api/auth/login", json={"username": username, "password": settings().demo_password})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['data']['token']}"}


@pytest.fixture(scope="session")
def manager(client):
    return _login(client, "manager")


@pytest.fixture(scope="session")
def scout(client):
    return _login(client, "scout")


@pytest.fixture(scope="session")
def admin(client):
    return _login(client, "admin")


@pytest.fixture(scope="session")
def rival(client):
    """Manager of another club (Aston Villa): must never see Newcastle's recruitment data."""
    return _login(client, "rival")


@pytest.fixture
def pg_admin():
    """Superuser connection inside a transaction that is always rolled back."""
    conn = psycopg.connect(settings().pg_admin_db_dsn)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture
def pg_app():
    """The least-privilege application login - row-level security and column grants apply."""
    conn = psycopg.connect(settings().pg_app_dsn)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


@pytest.fixture(scope="session")
def mdb():
    c = MongoClient(settings().mongo_admin_uri, serverSelectionTimeoutMS=5000)
    yield c[settings().mongo_db]
    c.close()


@pytest.fixture
def temp_plan(client, manager):
    """An empty, shared 4-4-2 transfer plan for Newcastle with a EUR 50m budget, owned by the manager."""
    r = client.post("/api/plans", headers=manager, json={
        "name": f"pytest {uuid.uuid4().hex[:8]}", "formation_id": 3, "budget_eur": 50_000_000,
        "start_from_squad": False})
    assert r.status_code == 201, r.text
    plan_id = r.json()["data"]["plan_id"]
    yield plan_id
    client.delete(f"/api/plans/{plan_id}", headers=manager)


# throw-away players whose delete was refused at the end of their test (e.g. still a departure in
# a plan that is torn down after them); retried once every test has finished
_LEFTOVER_PLAYERS: list[int] = []


@pytest.fixture(scope="session", autouse=True)
def _sweep_leftover_players(client, admin):
    yield
    for pid in _LEFTOVER_PLAYERS:
        client.delete(f"/api/admin/players/{pid}", headers=admin)


@pytest.fixture
def make_player(client, admin):
    """Create throw-away players through the admin API (deleted again afterwards), so tests
    can transfer, revalue and re-position players without touching the real data."""
    created = []

    def make(position="Centre-Forward", value=5_000_000, club=BARCELONA):
        pid = data(client.post("/api/admin/players", headers=admin, json={
            "name": f"Pytest {uuid.uuid4().hex[:6]}", "date_of_birth": "2000-01-01", "position": position,
            "nationality_id": 1, "market_value_eur": value, "current_club_id": club}))["player_id"]
        created.append(pid)
        return pid

    yield make
    for pid in created:
        if client.delete(f"/api/admin/players/{pid}", headers=admin).status_code >= 400:
            _LEFTOVER_PLAYERS.append(pid)


@pytest.fixture
def synced():
    """Deliver everything queued in the PostgreSQL outbox to MongoDB, then return."""
    from app import sync
    conn, client = sync.connect_pg(), sync.connect_mongo()

    def run():
        sync.drain_until_empty(conn, client[settings().mongo_db], timeout=30)

    yield run
    conn.close()
    client.close()


def data(r):
    """Unwrap the {data, trace} envelope, failing with the server's message on error."""
    assert r.status_code < 400, f"{r.status_code}: {r.text[:300]}"
    return r.json()["data"]
