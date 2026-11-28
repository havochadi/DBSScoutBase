"""Administration: role checks, a full player lifecycle (create -> update -> transfer ->
valuation -> delete with cascade) and ON DELETE RESTRICT."""
from __future__ import annotations

import pytest

from tests.conftest import BARCELONA, REAL_MADRID, data


@pytest.mark.parametrize("url", ["/api/admin/audit", "/api/admin/dbstats", "/api/admin/activity"])
def test_admin_endpoints_require_admin_role(client, manager, admin, url):
    assert client.get(url).status_code == 401
    assert client.get(url, headers=manager).status_code == 403
    assert client.get(url, headers=admin).status_code == 200


@pytest.mark.parametrize("name", ["partition_pruning", "trigram_search", "paid_transfers", "time_machine",
                                  "rls_plans", "target_finder", "mongo_zone", "mongo_text", "mongo_player"])
def test_explain_plans(client, admin, name):
    assert data(client.get(f"/api/admin/explain/{name}", headers=admin))


def test_player_lifecycle(client, admin):
    pid = data(client.post("/api/admin/players", headers=admin, json={
        "name": "Pytest Striker", "date_of_birth": "2004-05-05", "position": "Centre-Forward",
        "nationality_id": 1, "market_value_eur": 5_000_000, "current_club_id": BARCELONA}))["player_id"]
    try:
        assert pid >= 5_000_000                                              # app-created ids use their own sequence
        p = data(client.get(f"/api/players/{pid}"))
        assert p["market_value_eur"] == 5_000_000                             # valuation trigger synced the player row

        data(client.patch(f"/api/admin/players/{pid}", headers=admin, json={"height_cm": 185, "foot": "left"}))
        audit = data(client.get("/api/admin/audit", headers=admin))
        assert any(a["table_name"] == "players" and str(pid) in str(a["row_key"]) for a in audit), \
            "UPDATE was written to the audit log by trigger"

        t = data(client.post("/api/admin/transfers", headers=admin, json={
            "player_id": pid, "to_club_id": REAL_MADRID, "transfer_date": "2025-09-20",
            "fee_eur": 12_000_000, "new_value_eur": 9_000_000}))
        assert t["to_club_id"] == REAL_MADRID and t["fee_eur"] == 12_000_000
        p = data(client.get(f"/api/players/{pid}"))
        assert p["current_club_id"] == REAL_MADRID and p["market_value_eur"] == 9_000_000

        same = client.post("/api/admin/transfers", headers=admin, json={
            "player_id": pid, "to_club_id": REAL_MADRID, "transfer_date": "2025-10-01"})
        assert same.status_code == 409 and same.json()["code"] == "SB012"
        backdated = client.post("/api/admin/transfers", headers=admin, json={
            "player_id": pid, "to_club_id": BARCELONA, "transfer_date": "2025-01-01"})
        assert backdated.status_code == 409 and backdated.json()["code"] == "SB013"

        v = data(client.post("/api/admin/valuations", headers=admin, json={
            "player_id": pid, "valuation_date": "2025-09-30", "value_eur": 15_000_000}))
        assert v["market_value_eur"] == 15_000_000 and v["peak_value_eur"] == 15_000_000

        deps = data(client.get(f"/api/admin/players/{pid}/dependents", headers=admin))
        assert deps["transfers"] == 1 and deps["market_valuations"] >= 2 and deps["citizenships"] == 1
    finally:
        assert client.delete(f"/api/admin/players/{pid}", headers=admin).status_code == 200
    assert client.get(f"/api/players/{pid}").status_code == 404


def test_club_with_history_cannot_be_deleted(client, admin):
    r = client.delete(f"/api/admin/clubs/{BARCELONA}", headers=admin)
    assert r.status_code == 409 and r.json()["code"] == "23503"               # ON DELETE RESTRICT


def test_managers_cannot_create_players(client, manager):
    r = client.post("/api/admin/players", headers=manager, json={
        "name": "Nope", "date_of_birth": "2000-01-01", "position": "Goalkeeper", "nationality_id": 1,
        "market_value_eur": 1})
    assert r.status_code == 403


def test_login_failures_and_registration(client):
    assert client.post("/api/auth/login", json={"username": "manager", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "nobody-here", "password": "whatever1"}).status_code == 401
    r = client.post("/api/auth/register", json={"username": "x", "password": "short", "display_name": "X"})
    assert r.status_code in (400, 422)
