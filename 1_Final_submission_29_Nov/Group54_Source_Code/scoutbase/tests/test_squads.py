"""Squad builder: business rules enforced by PostgreSQL triggers, optimistic
concurrency, deferrable constraints, row-level security and the stored functions."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from tests.conftest import BARCELONA, HAALAND, MBAPPE, REAL_MADRID, data


def _slot(detail, code):
    return next(s for s in detail["slots"] if s["slot_code"] == code)


def test_sign_player_into_fitting_slot(client, manager, temp_squad):
    d = data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager, json={"player_id": HAALAND}))
    assert _slot(d, "LST")["player_id"] == HAALAND
    assert d["squad"]["squad_value_eur"] == 180_000_000


def test_wrong_position_rejected_by_trigger(client, manager, temp_squad):
    r = client.put(f"/api/squads/{temp_squad}/slots/GK", headers=manager, json={"player_id": MBAPPE})
    assert r.status_code == 409
    assert r.json()["code"] == "SB001" and "cannot play" in r.json()["error"]


def test_budget_enforced_by_trigger(client, manager, temp_squad):
    data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager, json={"player_id": HAALAND}))
    r = client.put(f"/api/squads/{temp_squad}/slots/RST", headers=manager, json={"player_id": MBAPPE})
    assert r.status_code == 409 and r.json()["code"] == "SB003"
    assert "Over budget" in r.json()["error"]


def _same_club_rows(pg_admin):
    """(slot, player) pairs for cheap players of one club, each paired with a 4-4-2 starting slot he can play."""
    return pg_admin.execute("""
        WITH club AS (SELECT current_club_id FROM players WHERE market_value_eur BETWEEN 1000000 AND 20000000
                        AND current_club_id IS NOT NULL GROUP BY 1 HAVING count(*) >= 12 ORDER BY 1 LIMIT 1)
        SELECT fs.slot_code, p.player_id
        FROM club, formation_slots fs, players p
        WHERE fs.formation_id = 3 AND fs.is_starter AND p.current_club_id = club.current_club_id
          AND p.market_value_eur BETWEEN 1000000 AND 20000000 AND player_fit(fs.role_code, p.player_id) IS NOT NULL
        ORDER BY p.player_id, fs.sort_order""").fetchall()


def test_club_limit_enforced_by_trigger(client, manager, temp_squad, pg_admin):
    # three cheap players from the same club, each paired with a slot they can play (max_per_club = 2)
    rows = _same_club_rows(pg_admin)
    used_slots, used_players, picks = set(), set(), []
    for slot, pid in rows:
        if slot not in used_slots and pid not in used_players:
            picks.append((slot, pid))
            used_slots.add(slot)
            used_players.add(pid)
    assert len(picks) >= 3
    for slot, pid in picks[:2]:
        data(client.put(f"/api/squads/{temp_squad}/slots/{slot}", headers=manager, json={"player_id": pid}))
    slot, pid = picks[2]
    r = client.put(f"/api/squads/{temp_squad}/slots/{slot}", headers=manager, json={"player_id": pid})
    assert r.status_code == 409 and r.json()["code"] == "SB002"


def test_replacing_a_player_frees_his_budget(client, manager, temp_squad):
    # EUR 200m budget: swapping Haaland (EUR 180m) for Mbappe (EUR 180m) in the same slot keeps the
    # squad at EUR 180m. The upsert's BEFORE INSERT trigger must not count the outgoing player.
    data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager, json={"player_id": HAALAND}))
    d = data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager, json={"player_id": MBAPPE}))
    assert _slot(d, "LST")["player_id"] == MBAPPE
    assert d["squad"]["squad_value_eur"] == 180_000_000


def test_replacing_a_club_mate_within_the_club_limit(client, manager, temp_squad, pg_admin):
    by_slot = {}
    for slot, pid in _same_club_rows(pg_admin):
        by_slot.setdefault(slot, []).append(pid)
    # slot s1 with two candidates (a, c) and a different slot s2 for a third club-mate b
    plan = next(((s1, ps[0], ps[1], s2, b) for s1, ps in by_slot.items() if len(ps) >= 2
                 for s2, qs in by_slot.items() if s2 != s1 for b in qs if b not in ps[:2]), None)
    assert plan, "test data: need three club-mates covering two slots"
    s1, a, c, s2, b = plan
    data(client.put(f"/api/squads/{temp_squad}/slots/{s1}", headers=manager, json={"player_id": a}))
    data(client.put(f"/api/squads/{temp_squad}/slots/{s2}", headers=manager, json={"player_id": b}))
    # the club is now at its limit (2); replacing a with c keeps it at 2, so the trigger must allow it
    d = data(client.put(f"/api/squads/{temp_squad}/slots/{s1}", headers=manager, json={"player_id": c}))
    assert _slot(d, s1)["player_id"] == c


def test_optimistic_concurrency(client, manager, temp_squad):
    d = data(client.get(f"/api/squads/{temp_squad}", headers=manager))
    v = d["squad"]["version"]
    data(client.patch(f"/api/squads/{temp_squad}", headers=manager, json={"version": v, "notes": "first writer"}))
    stale = client.patch(f"/api/squads/{temp_squad}", headers=manager, json={"version": v, "notes": "second writer"})
    assert stale.status_code == 409


def test_budget_cannot_drop_below_current_value(client, manager, temp_squad):
    data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager, json={"player_id": HAALAND}))
    v = data(client.get(f"/api/squads/{temp_squad}", headers=manager))["squad"]["version"]
    r = client.patch(f"/api/squads/{temp_squad}", headers=manager, json={"version": v, "budget_eur": 100_000_000})
    assert r.status_code == 409 and r.json()["code"] == "SB004"


def test_autofill_respects_every_rule(client, manager, temp_squad):
    d = data(client.post(f"/api/squads/{temp_squad}/autofill", headers=manager, json={"include_bench": False}))
    starters = [s for s in d["slots"] if s["is_starter"]]
    assert all(s["player_id"] for s in starters), "all 11 starting slots filled"
    assert all(s["fit"] is not None for s in starters), "every player fits his slot"
    assert d["squad"]["squad_value_eur"] <= 200_000_000
    per_club = {}
    for s in starters:
        per_club[s["current_club_id"]] = per_club.get(s["current_club_id"], 0) + 1
    assert max(per_club.values()) <= 2


def test_change_formation_keeps_players(client, manager, temp_squad):
    data(client.post(f"/api/squads/{temp_squad}/autofill", headers=manager, json={"include_bench": False}))
    before = data(client.get(f"/api/squads/{temp_squad}", headers=manager))
    kept = {s["player_id"] for s in before["slots"] if s["player_id"]}
    d = data(client.patch(f"/api/squads/{temp_squad}", headers=manager,
                          json={"version": before["squad"]["version"], "formation_id": 1}))   # 4-4-2 -> 4-3-3
    assert d["squad"]["formation_id"] == 1
    after = {s["player_id"] for s in d["slots"] if s["player_id"]}
    assert after <= kept and len(after) + (d["released"] or 0) == len(kept)


def test_single_captain(client, manager, temp_squad):
    data(client.post(f"/api/squads/{temp_squad}/autofill", headers=manager, json={"include_bench": False}))
    data(client.post(f"/api/squads/{temp_squad}/captain/GK", headers=manager))
    d = data(client.post(f"/api/squads/{temp_squad}/captain/LST", headers=manager))
    captains = [s["slot_code"] for s in d["slots"] if s["is_captain"]]
    assert captains == ["LST"]


def test_suggestions_fit_the_slot(client, manager, temp_squad):
    rows = data(client.get(f"/api/squads/{temp_squad}/suggest?slot=GK&limit=10", headers=manager))
    assert rows and all(r["position"] == "Goalkeeper" and r["fit"] is not None for r in rows)


def test_private_squad_hidden_by_row_level_security(client, manager, scout, temp_squad):
    assert client.get(f"/api/squads/{temp_squad}", headers=scout).status_code == 404
    assert client.delete(f"/api/squads/{temp_squad}", headers=scout).status_code == 404
    assert client.get(f"/api/squads/{temp_squad}", headers=manager).status_code == 200


def test_public_squad_is_read_only_for_others(client, scout):
    public = next(s for s in data(client.get("/api/squads", headers=scout)) if s["is_public"]
                  and s["owner"] != "scout")
    assert client.get(f"/api/squads/{public['squad_id']}", headers=scout).status_code == 200
    r = client.put(f"/api/squads/{public['squad_id']}/slots/SUB7", headers=scout, json={"player_id": HAALAND})
    assert r.status_code in (403, 404)


def test_anonymous_cannot_write(client, temp_squad):
    assert client.post("/api/squads", json={"name": "x", "formation_id": 1, "budget_eur": 5_000_000}).status_code == 401
    assert client.put(f"/api/squads/{temp_squad}/slots/GK", json={"player_id": HAALAND}).status_code == 401


def test_squad_payload_validation(client, manager):
    r = client.post("/api/squads", headers=manager, json={"name": "too rich", "formation_id": 1,
                                                          "budget_eur": 9_000_000_000})
    assert r.status_code == 422


# ------------------------------------------------------------ rules after the player changes
def test_budget_counts_the_price_paid_not_later_valuations(client, manager, admin, temp_squad, make_player):
    pid = make_player(value=150_000_000)
    d = data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager, json={"player_id": pid}))
    assert d["squad"]["spent_eur"] == 150_000_000
    data(client.post("/api/admin/valuations", headers=admin, json={
        "player_id": pid, "valuation_date": "2025-12-01", "value_eur": 400_000_000}))
    d = data(client.get(f"/api/squads/{temp_squad}", headers=manager))
    assert d["squad"]["spent_eur"] == 150_000_000 and d["squad"]["remaining_eur"] == 50_000_000
    assert d["squad"]["squad_value_eur"] == 400_000_000          # today's value is still reported
    assert d["violations"] == []
    # nothing about the squad got stuck: captaincy and a budget change still work
    v = data(client.post(f"/api/squads/{temp_squad}/captain/LST", headers=manager))["squad"]["version"]
    data(client.patch(f"/api/squads/{temp_squad}", headers=manager, json={"version": v, "budget_eur": 160_000_000}))


def test_transfer_that_breaks_the_club_limit_is_flagged(client, manager, admin, temp_squad, make_player):
    a, b, c = make_player(club=BARCELONA), make_player(club=BARCELONA), make_player(club=REAL_MADRID)
    for slot, pid in (("LST", a), ("RST", b), ("SUB1", c)):
        data(client.put(f"/api/squads/{temp_squad}/slots/{slot}", headers=manager, json={"player_id": pid}))
    moved = data(client.post("/api/admin/transfers", headers=admin, json={
        "player_id": c, "to_club_id": BARCELONA, "transfer_date": "2025-10-01"}))
    assert moved["squads_flagged"] == 1                         # the admin sees the consequence
    d = data(client.get(f"/api/squads/{temp_squad}", headers=manager))
    assert sorted((v["rule"], v["slot_code"]) for v in d["violations"]) == \
        [("club_limit", "LST"), ("club_limit", "RST"), ("club_limit", "SUB1")]
    assert d["squad"]["violations"] == 3
    # a flagged squad is not stuck: captaincy still works ...
    v = data(client.post(f"/api/squads/{temp_squad}/captain/LST", headers=manager))["squad"]["version"]
    # ... tightening the limit further is refused, loosening it resolves the violation
    r = client.patch(f"/api/squads/{temp_squad}", headers=manager, json={"version": v, "max_per_club": 1})
    assert r.status_code == 409 and r.json()["code"] == "SB004"
    d = data(client.patch(f"/api/squads/{temp_squad}", headers=manager, json={"version": v, "max_per_club": 3}))
    assert d["violations"] == [] and d["squad"]["violations"] == 0


def test_signing_into_an_over_limit_club_is_still_refused(client, manager, admin, temp_squad, make_player):
    a, b, c = make_player(club=BARCELONA), make_player(club=BARCELONA), make_player(club=REAL_MADRID)
    for slot, pid in (("LST", a), ("RST", b), ("SUB1", c)):
        data(client.put(f"/api/squads/{temp_squad}/slots/{slot}", headers=manager, json={"player_id": pid}))
    data(client.post("/api/admin/transfers", headers=admin, json={
        "player_id": c, "to_club_id": BARCELONA, "transfer_date": "2025-10-01"}))
    r = client.put(f"/api/squads/{temp_squad}/slots/SUB2", headers=manager,
                   json={"player_id": make_player(club=BARCELONA)})
    assert r.status_code == 409 and r.json()["code"] == "SB002"


def test_position_change_is_flagged(client, manager, admin, temp_squad, make_player):
    pid = make_player(position="Centre-Forward")
    data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager, json={"player_id": pid}))
    r = data(client.patch(f"/api/admin/players/{pid}", headers=admin, json={"position": "Goalkeeper"}))
    assert r["squads_flagged"] == 1
    d = data(client.get(f"/api/squads/{temp_squad}", headers=manager))
    assert [(v["rule"], v["slot_code"], v["player_id"]) for v in d["violations"]] == [("position", "LST", pid)]


def test_concurrent_signings_cannot_overspend(client, manager, temp_squad, make_player):
    # two EUR 120m strikers for a EUR 200m squad, signed at the same moment: the trigger locks the
    # squad row, so the second signing sees the first and exactly one of them fits
    a, b = make_player(value=120_000_000), make_player(value=120_000_000)
    start = threading.Barrier(2)

    def sign(slot, pid):
        start.wait()
        return client.put(f"/api/squads/{temp_squad}/slots/{slot}", headers=manager,
                          json={"player_id": pid}).status_code

    with ThreadPoolExecutor(2) as pool:
        codes = sorted(pool.map(sign, ("LST", "RST"), (a, b)))
    assert codes == [200, 409]
    assert data(client.get(f"/api/squads/{temp_squad}", headers=manager))["squad"]["spent_eur"] == 120_000_000


def test_signing_racing_a_revaluation_never_breaks_the_budget(client, manager, admin, temp_squad, make_player):
    # the signing prices the player at whichever value was committed when it ran - either way
    # the squad's spending stays within the budget, and it never changes afterwards
    pid = make_player(value=100_000_000)
    start = threading.Barrier(2)

    def sign():
        start.wait()
        return client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager, json={"player_id": pid})

    def revalue():
        start.wait()
        return client.post("/api/admin/valuations", headers=admin, json={
            "player_id": pid, "valuation_date": "2025-12-01", "value_eur": 250_000_000})

    with ThreadPoolExecutor(2) as pool:
        signing, valuation = pool.submit(sign), pool.submit(revalue)
        signed, _ = signing.result(), data(valuation.result())
    spent = data(client.get(f"/api/squads/{temp_squad}", headers=manager))["squad"]["spent_eur"]
    if signed.status_code == 200:
        assert spent == 100_000_000
    else:
        assert signed.json()["code"] == "SB003" and spent == 0


# ------------------------------------------------------------ optimistic concurrency on the lineup
def test_version_advances_on_every_lineup_change(client, manager, temp_squad):
    v0 = data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager,
                         json={"player_id": HAALAND}))["squad"]["version"]
    v1 = data(client.put(f"/api/squads/{temp_squad}/slots/LST", headers=manager,      # replaces the occupant:
                         json={"player_id": MBAPPE}))["squad"]["version"]              # ON CONFLICT DO UPDATE
    v2 = data(client.post(f"/api/squads/{temp_squad}/captain/LST", headers=manager))["squad"]["version"]
    assert v0 < v1 < v2
    stale = client.patch(f"/api/squads/{temp_squad}", headers=manager, json={"version": v0, "notes": "stale"})
    assert stale.status_code == 409
