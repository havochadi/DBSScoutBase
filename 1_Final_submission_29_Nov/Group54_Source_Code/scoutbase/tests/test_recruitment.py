"""Recruitment: squad audit, needs analysis, the target finder, and the shortlist pipeline -
a state machine with role rules enforced in PostgreSQL, an append-only history, and
club-scoped row-level security."""
from __future__ import annotations

import uuid

import psycopg
import pytest

from app.config import settings
from tests.conftest import ASTON_VILLA, NEWCASTLE, data


# ------------------------------------------------------------------ squad audit + needs
def test_squad_audit_lists_only_the_clubs_players(client, pg_admin):
    d = data(client.get(f"/api/club/squad?club={NEWCASTLE}"))
    ids = [p["player_id"] for p in d["players"]]
    assert len(ids) >= 20 and d["club"]["name"] == "Newcastle United"
    ours = {r[0] for r in pg_admin.execute(
        "SELECT player_id FROM players WHERE current_club_id = %s OR on_loan_from_club_id = %s",
        (NEWCASTLE, NEWCASTLE))}
    assert set(ids) <= ours
    s = d["summary"]
    assert s["first_team"] + s["loaned_out"] == len(ids)
    assert all(isinstance(p["flags"], list) for p in d["players"])


def test_needs_cover_every_role_and_are_ranked(client):
    rows = data(client.get(f"/api/club/needs?club={NEWCASTLE}"))
    assert {r["role_code"] for r in rows} == {"GK", "CB", "LB", "RB", "DM", "CM", "AM", "LW", "RW", "ST"}
    scores = [r["need_score"] for r in rows]
    assert scores == sorted(scores, reverse=True) and all(0 <= s <= 100 for s in scores)
    assert rows[0]["reasons"], "the biggest need is explained"


def test_needs_benchmark_is_the_leagues_upper_quartile(client, pg_admin):
    gk = next(r for r in data(client.get(f"/api/club/needs?club={NEWCASTLE}")) if r["role_code"] == "GK")
    best_per_club = [r[0] for r in pg_admin.execute("""
        SELECT max(r.rating) FROM players p JOIN clubs c ON c.club_id = p.current_club_id
        JOIN mv_player_ratings r USING (player_id)
        JOIN position_fit pf ON pf.position = r.pos_key AND pf.role_code = 'GK' AND pf.fit >= 85
        WHERE c.league_id = 'GB1' AND c.club_id <> %s GROUP BY c.club_id ORDER BY 1""", (NEWCASTLE,))]
    # percentile_disc(0.75) returns a real club's best keeper, in the upper half of the league
    assert gk["benchmark"] in best_per_club
    assert gk["benchmark"] >= best_per_club[len(best_per_club) // 2]


def test_sell_candidates_come_from_the_squad(client):
    rows = data(client.get(f"/api/club/sell-candidates?club={NEWCASTLE}"))
    assert rows and all(r["reason"] for r in rows)


# ------------------------------------------------------------------ target finder
def test_targets_respect_the_limits(client):
    d = data(client.get(f"/api/recruit/targets?club={NEWCASTLE}&role=GK&max_fee=30000000&max_age=26&limit=25"))
    rows = d["targets"]
    assert rows
    assert all(r["club_id"] != NEWCASTLE for r in rows), "never the club's own players"
    assert all(r["market_value_eur"] <= 30_000_000 and r["age"] <= 26 and r["fit"] >= 80 for r in rows)
    scores = [float(r["score"]) for r in rows]
    assert scores == sorted(scores, reverse=True)
    for r in rows:
        assert all(0 <= float(r[f"c_{k}"]) <= 1 for k in ("quality", "upgrade", "value", "youth", "availability", "contract"))


def test_weights_change_the_ranking(client):
    base = f"/api/recruit/targets?club={NEWCASTLE}&role=ST&max_fee=25000000&limit=15"
    value_only = data(client.get(base + "&w_quality=0&w_upgrade=0&w_value=100&w_youth=0&w_availability=0&w_contract=0"))["targets"]
    # with all the weight on value, the score IS the value component
    assert all(abs(float(r["score"]) - 100 * float(r["c_value"])) < 0.11 for r in value_only)
    assert client.get(base + "&w_quality=0&w_upgrade=0&w_value=0&w_youth=0&w_availability=0&w_contract=0").status_code == 400


def test_undervalued_filter_uses_the_ai_range(client):
    rows = data(client.get(f"/api/recruit/targets?club={NEWCASTLE}&role=CB&undervalued=true&limit=20"))["targets"]
    assert rows and all(r["value_verdict"] == "undervalued" and r["market_value_eur"] < r["ai_low_eur"] for r in rows)


def test_style_reference_needs_event_data(client):
    r = client.get(f"/api/recruit/targets?club={NEWCASTLE}&role=ST&like=418560")    # Haaland: no StatsBomb minutes
    assert r.status_code == 404


def test_style_similarity_reranks_with_mongodb(client):
    d = data(client.get(f"/api/recruit/targets?club={NEWCASTLE}&role=AM&like=28003&max_fee=80000000&limit=10"))
    assert d["style"]["reference"]["player_id"] == 28003 and d["style"]["covered"] > 0
    covered = [r for r in d["targets"] if r["c_style"] is not None]
    assert covered and d["targets"][0]["c_style"] is not None               # style-matched players rank first


# ------------------------------------------------------------------ shortlist pipeline
@pytest.fixture
def target(client, scout, make_player):
    """A player the scout puts on Newcastle's shortlist."""
    pid = make_player(position="Goalkeeper", value=12_000_000)
    return data(client.post("/api/shortlist", headers=scout, json={"player_id": pid, "role_code": "GK"}))


def move(client, headers, t, status, **extra):
    return client.patch(f"/api/shortlist/{t['target_id']}", headers=headers, json={"status": status, **extra})


def test_new_target_starts_identified_and_is_shared_with_the_club(client, manager, target):
    assert target["status"] == "identified" and target["club_id"] == NEWCASTLE
    assert target["target_id"] in [t["target_id"] for t in data(client.get("/api/shortlist", headers=manager))["targets"]]


def test_other_clubs_cannot_see_or_touch_the_shortlist(client, rival, target):
    assert target["target_id"] not in [t["target_id"] for t in data(client.get("/api/shortlist", headers=rival))["targets"]]
    assert client.patch(f"/api/shortlist/{target['target_id']}", headers=rival, json={"priority": 1}).status_code == 404
    assert client.delete(f"/api/shortlist/{target['target_id']}", headers=rival).status_code == 404


def test_two_clubs_can_chase_the_same_player(client, rival, target):
    t = data(client.post("/api/shortlist", headers=rival, json={"player_id": target["player_id"]}))
    assert t["club_id"] == ASTON_VILLA
    client.delete(f"/api/shortlist/{t['target_id']}", headers=rival)


def test_illegal_move_rejected_by_the_state_machine(client, manager, target):
    r = move(client, manager, target, "signed")                         # identified -> signed is not a legal move
    assert r.status_code == 409 and r.json()["code"] == "SB031" and "Allowed from identified" in r.json()["hint"]


def test_only_a_manager_opens_negotiations(client, scout, manager, target):
    t = data(move(client, scout, target, "shortlisted"))
    r = move(client, scout, t, "negotiating", max_fee_eur=15_000_000)
    assert r.status_code == 409 and r.json()["code"] == "SB032"
    r = move(client, manager, t, "negotiating")                         # no ceiling: CHECK constraint
    assert r.status_code == 400 and "maximum fee" in r.json()["error"]
    t = data(move(client, manager, t, "negotiating", max_fee_eur=15_000_000))
    t = data(move(client, manager, t, "signed"))
    assert t["status"] == "signed"
    r = move(client, manager, t, "rejected")                            # signed is final
    assert r.status_code == 409 and "final" in r.json()["hint"]


def test_history_is_written_by_the_trigger(client, manager, scout, target):
    move(client, scout, target, "scouting")
    move(client, scout, target, "shortlisted")
    rows = data(client.get(f"/api/shortlist/{target['target_id']}/history", headers=manager))
    assert [(r["from_status"], r["to_status"]) for r in rows] == \
        [(None, "identified"), ("identified", "scouting"), ("scouting", "shortlisted")]
    assert rows[-1]["changed_by"] == "Sam Scout"


def test_application_login_cannot_forge_history(pg_app, target):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        pg_app.execute("INSERT INTO target_events (target_id, to_status) VALUES (%s, 'signed')", (target["target_id"],))


def test_stale_version_is_a_conflict(client, manager, target):
    data(client.patch(f"/api/shortlist/{target['target_id']}", headers=manager,
                      json={"version": target["version"], "priority": 1}))
    r = client.patch(f"/api/shortlist/{target['target_id']}", headers=manager,
                     json={"version": target["version"], "priority": 2})
    assert r.status_code == 409


def test_own_players_and_duplicates_are_refused(client, manager, scout, make_player, target):
    own = make_player(club=NEWCASTLE)
    r = client.post("/api/shortlist", headers=manager, json={"player_id": own})
    assert r.status_code == 409 and r.json()["code"] == "SB030"
    assert client.post("/api/shortlist", headers=manager, json={"player_id": target["player_id"]}).status_code == 409


def test_removing_a_target(client, manager, scout, make_player):
    pid = make_player()
    t = data(client.post("/api/shortlist", headers=manager, json={"player_id": pid}))
    assert client.delete(f"/api/shortlist/{t['target_id']}", headers=scout).status_code == 404   # not the scout's
    assert client.delete(f"/api/shortlist/{t['target_id']}", headers=manager).status_code == 200


def test_unverified_member_works_alone(client, make_player):
    """A self-registered account names its club but is not verified: it can add its own targets,
    but the club's shared shortlist stays hidden (app_staff_club() is NULL)."""
    name = f"pytest_{uuid.uuid4().hex[:8]}"
    session = data(client.post("/api/auth/register", json={"username": name, "display_name": "Pytest Newbie",
                                                            "password": "longenough1", "club_id": NEWCASTLE}))
    h = {"Authorization": f"Bearer {session['token']}"}
    try:
        assert session["user"]["club_verified"] is False
        mine = data(client.post("/api/shortlist", headers=h, json={"player_id": make_player()}))
        visible = data(client.get("/api/shortlist", headers=h))["targets"]
        assert [t["target_id"] for t in visible] == [mine["target_id"]]
    finally:
        with psycopg.connect(settings().pg_admin_db_dsn) as conn:
            conn.execute("DELETE FROM app_users WHERE username = %s", (name,))
