"""Transfer plans: budget net of sales, positions and departures enforced by PostgreSQL
triggers; optimistic concurrency, deferrable constraints, row locks and club-scoped
row-level security."""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest

from tests.conftest import BARCELONA, HAALAND, NEWCASTLE, data

TRUBIN = 537844          # Benfica goalkeeper, EUR 28m


def _slot(detail, code):
    return next(s for s in detail["slots"] if s["slot_code"] == code)


def put(client, headers, plan, slot, pid, **body):
    return client.put(f"/api/plans/{plan}/slots/{slot}", headers=headers, json={"player_id": pid, **body})


# ------------------------------------------------------------------ placing players
def test_own_player_is_free_and_a_signing_costs_his_value(client, manager, temp_plan, make_player):
    own = make_player(club=NEWCASTLE, value=30_000_000)
    target = make_player(club=BARCELONA, value=20_000_000)
    data(put(client, manager, temp_plan, "LST", own))
    d = data(put(client, manager, temp_plan, "RST", target))
    assert (_slot(d, "LST")["source"], _slot(d, "LST")["fee_eur"]) == ("squad", 0)
    assert (_slot(d, "RST")["source"], _slot(d, "RST")["fee_eur"]) == ("signing", 20_000_000)
    assert d["plan"]["net_spend_eur"] == 20_000_000 and d["plan"]["remaining_eur"] == 30_000_000


def test_wrong_position_rejected_by_trigger(client, manager, temp_plan, make_player):
    r = put(client, manager, temp_plan, "GK", make_player(position="Centre-Forward"))
    assert r.status_code == 409 and r.json()["code"] == "SB001" and "cannot play" in r.json()["error"]


def test_budget_enforced_by_trigger(client, manager, temp_plan):
    r = put(client, manager, temp_plan, "LST", HAALAND)                # EUR 180m against a EUR 50m budget
    assert r.status_code == 409 and r.json()["code"] == "SB003" and "Over budget" in r.json()["error"]


def test_explicit_bid_and_shortlist_ceiling_set_the_fee(client, manager, temp_plan, make_player):
    a, b = make_player(value=20_000_000), make_player(value=20_000_000)
    d = data(put(client, manager, temp_plan, "LST", a, fee_eur=12_000_000))
    assert _slot(d, "LST")["fee_eur"] == 12_000_000                    # the client's bid
    data(client.post("/api/shortlist", headers=manager, json={"player_id": b, "max_fee_eur": 15_000_000}))
    d = data(put(client, manager, temp_plan, "RST", b))
    assert _slot(d, "RST")["fee_eur"] == 15_000_000                    # the ceiling agreed in the pipeline


def test_replacing_a_signing_frees_his_fee(client, manager, temp_plan, make_player):
    a, b = make_player(value=40_000_000), make_player(value=45_000_000)
    data(put(client, manager, temp_plan, "LST", a))
    d = data(put(client, manager, temp_plan, "LST", b))                # 45m fits only if a's 40m is released
    assert _slot(d, "LST")["player_id"] == b and d["plan"]["net_spend_eur"] == 45_000_000


def test_moving_a_signing_keeps_his_agreed_fee(client, manager, temp_plan, make_player):
    a = make_player(value=20_000_000)
    data(put(client, manager, temp_plan, "LST", a, fee_eur=11_000_000))
    d = data(put(client, manager, temp_plan, "RST", a))
    assert _slot(d, "RST")["fee_eur"] == 11_000_000 and _slot(d, "LST")["player_id"] is None


# ------------------------------------------------------------------ departures
def test_a_sale_pays_for_a_signing(client, manager, temp_plan, make_player):
    seller = make_player(club=NEWCASTLE, value=40_000_000)
    star = make_player(value=80_000_000)
    assert put(client, manager, temp_plan, "LST", star).json()["code"] == "SB003"
    d = data(client.post(f"/api/plans/{temp_plan}/departures", headers=manager, json={"player_id": seller}))
    assert d["plan"]["sales_income_eur"] == 40_000_000                  # default fee: his market value
    d = data(put(client, manager, temp_plan, "LST", star))
    assert d["plan"]["net_spend_eur"] == 40_000_000
    # the signing now depends on the sale: cancelling it is refused
    r = client.delete(f"/api/plans/{temp_plan}/departures/{seller}", headers=manager)
    assert r.status_code == 409 and r.json()["code"] == "SB003"


def test_only_the_clubs_own_players_can_leave(client, manager, temp_plan, make_player):
    r = client.post(f"/api/plans/{temp_plan}/departures", headers=manager, json={"player_id": make_player()})
    assert r.status_code == 409 and r.json()["code"] == "SB007"


def test_departing_player_leaves_the_lineup_in_the_same_transaction(client, manager, temp_plan, make_player):
    own = make_player(club=NEWCASTLE)
    data(put(client, manager, temp_plan, "LST", own))
    d = data(client.post(f"/api/plans/{temp_plan}/departures", headers=manager, json={"player_id": own, "kind": "loan"}))
    assert _slot(d, "LST")["player_id"] is None and [x["player_id"] for x in d["departures"]] == [own]
    r = put(client, manager, temp_plan, "LST", own)                    # ... and cannot be planned in while leaving
    assert r.status_code == 409 and r.json()["code"] == "SB006"


def test_a_release_brings_in_no_fee(client, manager, temp_plan, make_player):
    own = make_player(club=NEWCASTLE, value=9_000_000)
    d = data(client.post(f"/api/plans/{temp_plan}/departures", headers=manager,
                         json={"player_id": own, "kind": "release", "fee_eur": 9_000_000}))
    assert d["departures"][0]["fee_eur"] == 0 and d["plan"]["sales_income_eur"] == 0


# ------------------------------------------------------------------ settings, versions, formation
def test_optimistic_concurrency(client, manager, temp_plan):
    v = data(client.get(f"/api/plans/{temp_plan}", headers=manager))["plan"]["version"]
    data(client.patch(f"/api/plans/{temp_plan}", headers=manager, json={"version": v, "notes": "first writer"}))
    stale = client.patch(f"/api/plans/{temp_plan}", headers=manager, json={"version": v, "notes": "second writer"})
    assert stale.status_code == 409


def test_version_advances_on_every_lineup_change(client, manager, temp_plan, make_player):
    a, b = make_player(), make_player()
    v0 = data(put(client, manager, temp_plan, "LST", a))["plan"]["version"]
    v1 = data(put(client, manager, temp_plan, "LST", b))["plan"]["version"]
    v2 = data(client.delete(f"/api/plans/{temp_plan}/slots/LST", headers=manager))["plan"]["version"]
    assert v0 < v1 < v2
    assert client.patch(f"/api/plans/{temp_plan}", headers=manager, json={"version": v0, "notes": "x"}).status_code == 409


def test_budget_cannot_drop_below_net_spend(client, manager, temp_plan, make_player):
    data(put(client, manager, temp_plan, "LST", make_player(value=30_000_000)))
    v = data(client.get(f"/api/plans/{temp_plan}", headers=manager))["plan"]["version"]
    r = client.patch(f"/api/plans/{temp_plan}", headers=manager, json={"version": v, "budget_eur": 20_000_000})
    assert r.status_code == 409 and r.json()["code"] == "SB004"


def test_autopick_places_only_own_players_who_fit(client, manager, temp_plan):
    d = data(client.post(f"/api/plans/{temp_plan}/autopick", headers=manager, json={"include_bench": True}))
    placed = [s for s in d["slots"] if s["player_id"]]
    assert d["placed"] == len(placed) >= 11
    assert all(s["source"] == "squad" and s["fee_eur"] == 0 and s["fit"] for s in placed)
    assert d["plan"]["net_spend_eur"] == 0


def test_change_formation_keeps_players(client, manager, temp_plan):
    before = data(client.post(f"/api/plans/{temp_plan}/autopick", headers=manager, json={"include_bench": True}))
    kept = {s["player_id"] for s in before["slots"] if s["player_id"]}
    d = data(client.patch(f"/api/plans/{temp_plan}", headers=manager,
                          json={"version": before["plan"]["version"], "formation_id": 1}))    # 4-4-2 -> 4-3-3
    assert d["plan"]["formation_id"] == 1
    after = {s["player_id"] for s in d["slots"] if s["player_id"]}
    assert after <= kept and len(after) + (d["released"] or 0) == len(kept)
    assert all(s["fit"] for s in d["slots"] if s["player_id"])


def test_suggestions_come_from_three_pools_and_fit(client, manager, temp_plan):
    rows = data(client.get(f"/api/plans/{temp_plan}/suggest?slot=GK&limit=5", headers=manager))
    assert {"squad", "market"} <= {r["pool"] for r in rows}
    assert all(r["fit"] for r in rows)
    assert all(r["fee_eur"] == 0 for r in rows if r["pool"] == "squad")
    assert all(r["fee_eur"] <= 50_000_000 for r in rows if r["pool"] == "market")


def test_needs_impact_shows_a_signing_fixing_a_role(client, manager, temp_plan):
    # a real goalkeeper: a player created mid-test is not in the ratings materialised view yet
    d = data(put(client, manager, temp_plan, "GK", TRUBIN))
    row = next(r for r in d["impact"] if r["role_code"] == "GK")
    assert row["via_signing"] is True and row["after_depth_in_plan"] == 1


# ------------------------------------------------------------------ world changes after planning
def test_sold_squad_player_flags_the_plan(client, manager, admin, temp_plan, make_player):
    own = make_player(club=NEWCASTLE)
    data(put(client, manager, temp_plan, "LST", own))
    moved = data(client.post("/api/admin/transfers", headers=admin, json={
        "player_id": own, "to_club_id": BARCELONA, "transfer_date": "2025-10-01"}))
    assert moved["plans_flagged"] >= 1                                   # the admin sees the consequence
    d = data(client.get(f"/api/plans/{temp_plan}", headers=manager))
    assert [(v["rule"], v["player_id"]) for v in d["violations"]] == [("left_club", own)]


def test_position_change_is_flagged(client, manager, admin, temp_plan, make_player):
    pid = make_player(position="Centre-Forward")
    data(put(client, manager, temp_plan, "LST", pid))
    assert data(client.patch(f"/api/admin/players/{pid}", headers=admin, json={"position": "Goalkeeper"}))["plans_flagged"] == 1
    d = data(client.get(f"/api/plans/{temp_plan}", headers=manager))
    assert [(v["rule"], v["slot_code"]) for v in d["violations"]] == [("position", "LST")]


def test_fee_is_fixed_when_signed_not_repriced(client, manager, admin, temp_plan, make_player):
    pid = make_player(value=30_000_000)
    data(put(client, manager, temp_plan, "LST", pid))
    data(client.post("/api/admin/valuations", headers=admin, json={
        "player_id": pid, "valuation_date": "2025-12-01", "value_eur": 90_000_000}))
    d = data(client.get(f"/api/plans/{temp_plan}", headers=manager))
    assert d["plan"]["net_spend_eur"] == 30_000_000 and d["violations"] == []


# ------------------------------------------------------------------ concurrency
def test_concurrent_signings_cannot_overspend(client, manager, temp_plan, make_player):
    # two EUR 30m signings against a EUR 50m budget at the same moment: the trigger locks the
    # plan row, so the second sees the first and exactly one of them fits
    a, b = make_player(value=30_000_000), make_player(value=30_000_000)
    start = threading.Barrier(2)

    def sign(slot, pid):
        start.wait()
        return put(client, manager, temp_plan, slot, pid).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(sign, ("LST", "RST"), (a, b)))
    assert codes == [200, 409]
    assert data(client.get(f"/api/plans/{temp_plan}", headers=manager))["plan"]["net_spend_eur"] == 30_000_000


# ------------------------------------------------------------------ who may see and change a plan
def test_shared_plan_is_read_only_for_club_colleagues(client, scout, temp_plan, make_player):
    assert client.get(f"/api/plans/{temp_plan}", headers=scout).status_code == 200
    r = put(client, scout, temp_plan, "LST", make_player())
    assert r.status_code in (403, 404)


def test_other_clubs_cannot_see_a_plan(client, rival, temp_plan):
    assert client.get(f"/api/plans/{temp_plan}", headers=rival).status_code == 404
    assert temp_plan not in [p["plan_id"] for p in data(client.get("/api/plans", headers=rival))]
    assert client.delete(f"/api/plans/{temp_plan}", headers=rival).status_code == 404


def test_private_plan_hidden_from_colleagues(client, manager, scout):
    pid = data(client.post("/api/plans", headers=manager, json={
        "name": f"pytest private {uuid.uuid4().hex[:6]}", "formation_id": 1, "budget_eur": 1_000_000,
        "is_shared": False, "start_from_squad": False}))["plan_id"]
    try:
        assert client.get(f"/api/plans/{pid}", headers=scout).status_code == 404
    finally:
        client.delete(f"/api/plans/{pid}", headers=manager)


def test_only_managers_hold_plans(client, scout):
    r = client.post("/api/plans", headers=scout, json={"name": "x", "formation_id": 1, "budget_eur": 1})
    assert r.status_code == 403


def test_row_level_security_rejects_a_scout_plan_even_without_the_api_check(pg_app):
    """The API refuses scouts first; the WITH CHECK policy is the second line of defence."""
    pg_app.execute("SELECT set_config('app.user_id', (SELECT user_id::text FROM app_users WHERE username = 'scout'), true),"
                   " set_config('app.role', 'scout', true)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        pg_app.execute("INSERT INTO transfer_plans (owner_id, club_id, name, formation_id, budget_eur) "
                       "VALUES (app_user_id(), %s, 'sneaky', 1, 0)", (NEWCASTLE,))


def test_anonymous_cannot_write(client, temp_plan):
    assert client.post("/api/plans", json={"name": "x", "formation_id": 1, "budget_eur": 5}).status_code == 401
    assert client.put(f"/api/plans/{temp_plan}/slots/GK", json={"player_id": HAALAND}).status_code == 401


def test_plan_payload_validation(client, manager):
    r = client.post("/api/plans", headers=manager, json={"name": "too rich", "formation_id": 1,
                                                         "budget_eur": 9_000_000_000})
    assert r.status_code == 422
