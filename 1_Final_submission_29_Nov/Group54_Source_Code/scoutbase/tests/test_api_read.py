"""Read endpoints: every page of the UI can load its data, and responses have the
shape the front-end expects (the {data, trace} envelope, with the query trace)."""
from __future__ import annotations

import pytest

from tests.conftest import BARCELONA, HAALAND, MBAPPE, YAMAL, data

PUBLIC_GETS = [
    "/api/meta", "/api/health", "/api/activity",
    "/api/search?q=mbape", "/api/players?q=haaland", "/api/players?position=Attack&max_age=21&sort=rating",
    "/api/players?league=GB1&page=2", "/api/players/filters", f"/api/players/compare?ids={MBAPPE},{HAALAND}",
    f"/api/players/{MBAPPE}", f"/api/players/{MBAPPE}/values", f"/api/players/{MBAPPE}/transfers",
    f"/api/players/{MBAPPE}/career", f"/api/players/{MBAPPE}/injuries", f"/api/players/{MBAPPE}/teammates",
    f"/api/players/{MBAPPE}/events",
    "/api/clubs", "/api/clubs?q=barca", f"/api/clubs/{BARCELONA}", f"/api/clubs/{BARCELONA}/squad-at?on=2015-06-06",
    "/api/market/seasons", "/api/market/overview?season=2025", "/api/market/spenders?season=2025",
    "/api/market/flows", "/api/market/age-curve", "/api/market/momentum", "/api/market/deals",
    "/api/market/deals?kind=overpays", "/api/market/roi", "/api/market/agents", "/api/market/expiring",
    "/api/market/dream-xi", "/api/market/dream-xi?formation_id=2&max_age=21",
    "/api/formations", "/api/squads", "/api/competitions", "/api/matches?competition=WC2022",
    "/api/zone?x1=102&y1=18&x2=120&y2=62&types=Shot", "/api/leaders?metric=xg",
    "/api/leaders?metric=progressive_passes&per90=true&group=MID", "/api/sbplayers/5503",
    "/api/reports", "/api/reports?q=progressive", "/api/reports/stats",
    "/api/insights/similar/28003", "/api/insights/similar/28003?max_value=20000000",
    f"/api/insights/path?from={YAMAL}&to=8198", f"/api/insights/network/{MBAPPE}?depth=2",
    "/api/bench/workloads", "/api/bench/history",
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


def test_player_list_pagination_and_total(client):
    r1 = client.get("/api/players?league=GB1&page=1").json()
    r2 = client.get("/api/players?league=GB1&page=2").json()
    assert r1["total"] == r2["total"] > len(r1["data"])                 # count(*) OVER () in the same query
    ids1 = {r["player_id"] for r in r1["data"]}
    ids2 = {r["player_id"] for r in r2["data"]}
    assert ids1 and ids1.isdisjoint(ids2)


def test_time_machine_squad(client):
    rows = data(client.get(f"/api/clubs/{BARCELONA}/squad-at?on=2015-06-06"))
    names = " ".join(r["name"] for r in rows)
    assert "Messi" in names


def test_world_cup_final_match_centre(client):
    matches = data(client.get("/api/matches?competition=WC2022"))
    final = next(m for m in matches if m["stage"] == "Final")
    shots = data(client.get(f"/api/matches/{final['_id']}/shots"))
    assert len(shots) > 20
    assert all(s.get("period", 1) < 5 for s in shots)   # penalty shoot-out excluded from xG


def test_invalid_query_parameters_rejected(client):
    assert client.get("/api/zone?x1=200&y1=0&x2=120&y2=80").status_code == 422
    assert client.get("/api/players?page=0").status_code == 422
    assert client.get("/api/players/not-a-number").status_code == 422


def test_unknown_player_404(client):
    assert client.get("/api/players/999999999").status_code == 404
