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
    "/api/reports", "/api/reports/stats",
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
