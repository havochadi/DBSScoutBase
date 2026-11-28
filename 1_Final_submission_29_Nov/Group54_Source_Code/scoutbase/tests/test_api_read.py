"""Read endpoints: every page of the UI can load its data, and responses have the
shape the front-end expects (the {data, trace} envelope, with the query trace)."""
from __future__ import annotations

import pytest

from tests.conftest import HAALAND, MBAPPE, data

PUBLIC_GETS = [
    "/api/meta", "/api/health", "/api/activity", "/api/search?q=mbape", "/api/players/filters",
    f"/api/players/compare?ids={MBAPPE},{HAALAND}", f"/api/players/{MBAPPE}", f"/api/players/{MBAPPE}/values",
    f"/api/players/{MBAPPE}/career", f"/api/players/{MBAPPE}/events",
    "/api/formations", "/api/plans",
    "/api/club/squad?club=762", "/api/club/needs?club=762", "/api/club/sell-candidates?club=762",
    "/api/recruit/targets?club=762&role=GK", "/api/recruit/targets?club=11&role=ST&max_fee=30000000&undervalued=true",
    "/api/ai/model", "/api/ai/players/418560", "/api/ai/mispriced", "/api/ai/mispriced?kind=overvalued&position=Attack",
    "/api/insights/links/315858?club=762", "/api/insights/similar/28003", "/api/insights/similar/28003?max_value=20000000",
    "/api/reports", "/api/reports/stats", "/api/club/finances?club=762",
    "/api/bench/workloads", "/api/bench/results", "/api/bench/history",
]


@pytest.mark.parametrize("url", PUBLIC_GETS)
def test_public_endpoint_ok(client, url):
    r = client.get(url)
    assert r.status_code == 200, r.text[:300]
    body = r.json()
    assert "data" in body and "trace" in body
    assert isinstance(body["trace"], list)


def test_security_headers_and_static_ui(client):
    r = client.get("/")
    assert r.status_code == 200 and "<html" in r.text.lower()
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["X-Frame-Options"] == "DENY"


def test_fuzzy_search_tolerates_typos(client):
    names = [p["name"] for p in data(client.get("/api/search?q=mbape"))["players"]]
    assert any("Mbapp" in n for n in names)


def test_player_detail_and_event_profile(client):
    d = data(client.get(f"/api/players/{MBAPPE}"))
    assert d["name"].startswith("Kylian") and 40 <= d["rating"] <= 99
    ev = client.get(f"/api/players/{MBAPPE}/events")                     # same player, event data from MongoDB
    assert ev.status_code == 200 and {t["engine"] for t in ev.json()["trace"]} >= {"mongodb"}


def test_value_history_is_chronological(client):
    rows = data(client.get(f"/api/players/{HAALAND}/values"))["values"]
    dates = [r["valuation_date"] for r in rows]
    assert dates == sorted(dates) and len(dates) > 10


def test_invalid_query_parameters_rejected(client):
    assert client.get("/api/recruit/targets?role=XX").status_code == 422
    assert client.get("/api/ai/mispriced?limit=1").status_code == 422
    assert client.get("/api/players/not-a-number").status_code == 422


def test_unknown_player_404(client):
    assert client.get("/api/players/999999999").status_code == 404


def test_event_profile_has_heatmap_inside_the_pitch(client):
    d = data(client.get(f"/api/players/{MBAPPE}/events"))
    assert d["heatmap"], "located events are binned by the $floor/$group pipeline"
    assert all(0 <= c["x"] <= 12 and 0 <= c["y"] <= 8 and c["n"] > 0 for c in d["heatmap"])


def test_pass_network_for_a_match_he_played(client):
    match_id = data(client.get(f"/api/players/{MBAPPE}/events"))["matches"][0]["match_id"]
    d = data(client.get(f"/api/players/{MBAPPE}/matches/{match_id}/passnetwork"))
    ids = {n["_id"] for n in d["nodes"]}
    assert d["nodes"] and d["edges"]
    assert all(e["n"] >= 3 and e["_id"]["a"] in ids for e in d["edges"])   # pairs with 3+ passes, from his team
    assert client.get(f"/api/players/{MBAPPE}/matches/1/passnetwork").status_code == 404


def test_both_engines_agree_on_dressing_room_links(client, manager):
    d = data(client.get("/api/insights/links/346707", headers=manager))    # Sean Longstaff, ex-Newcastle
    c = d["comparison"]
    assert c["agree"], c                    # recursive CTE (PostgreSQL) == $graphLookup (MongoDB)
    assert c["sql"]["direct"] == sum(1 for l in d["links"] if l["depth"] == 1) > 0


def test_club_finances_total_row_matches_the_seasons(pg_admin):
    """The GROUPING SETS total row equals the sum of the per-season rows."""
    row = pg_admin.execute("""
        SELECT t.spent_eur, t.received_eur, sum(s.spent_eur), sum(s.received_eur)
        FROM mv_club_finances t JOIN mv_club_finances s ON s.club_id = t.club_id AND NOT s.is_total
        WHERE t.club_id = 762 AND t.is_total GROUP BY t.spent_eur, t.received_eur""").fetchone()
    assert row[0] == row[2] and row[1] == row[3]


def test_live_benchmark_needs_a_signed_in_user(client):
    assert client.post("/api/bench/run", json={"workload": "pass_network", "iterations": 5}).status_code == 401

