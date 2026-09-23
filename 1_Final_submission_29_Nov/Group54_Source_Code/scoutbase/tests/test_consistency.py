"""The same data lives in both engines (the event data for the benchmark, the teammate
graph for the network page). These tests prove both engines return identical answers,
which is what makes the performance comparison meaningful."""
from __future__ import annotations

import pytest

from tests.conftest import MBAPPE, data
from benchmarks import workloads as W


def test_event_counts_match(pg_admin, mdb):
    pg_n = pg_admin.execute("SELECT count(*) FROM bench.sb_events").fetchone()[0]
    assert pg_n == mdb.events.estimated_document_count() > 800_000


def test_xg_leaderboard_identical(pg_admin, mdb):
    pg_rows = pg_admin.execute(W.SQL_XG_LEADERS).fetchall()
    mongo_rows = list(mdb.events.aggregate([
        {"$match": {"type": "Shot"}},
        {"$group": {"_id": "$player.id", "xg": {"$sum": "$xg"}, "shots": {"$sum": 1}}},
        {"$sort": {"xg": -1}}, {"$limit": 20}]))
    assert [r[0] for r in pg_rows[:10]] == [d["_id"] for d in mongo_rows[:10]]
    for r, d in zip(pg_rows, mongo_rows):
        assert r[2] == d["shots"] and abs(float(r[3]) - d["xg"]) < 1e-9     # same doubles, summed in another order


@pytest.mark.parametrize("box", [(102, 120, 18, 62), (60, 90, 0, 40), (88.5, 101.2, 30.3, 52.9)])
def test_zone_queries_identical_in_every_variant(pg_admin, mdb, box):
    x1, x2, y1, y2 = box
    btree_pg = {str(r[0]) for r in pg_admin.execute(W.SQL_ZONE_SHOTS, box)}
    gist_pg = {str(r[0]) for r in pg_admin.execute(W.SQL_ZONE_SPATIAL, (x1, y1, x2, y2))}
    btree_mg = {d["_id"] for d in mdb.events.find(
        {"type": "Shot", "loc.0": {"$gte": x1, "$lte": x2}, "loc.1": {"$gte": y1, "$lte": y2}}, {"_id": 1})}
    geo_mg = {d["_id"] for d in mdb.events.find(
        {"loc": {"$geoWithin": {"$box": [[x1, y1], [x2, y2]]}}, "type": "Shot"}, {"_id": 1})}
    assert btree_pg == gist_pg == btree_mg == geo_mg and btree_pg


def test_pass_network_identical(pg_admin, mdb):
    match = mdb.matches.find_one({}, sort=[("_id", 1)])
    team = match["home"]["team_id"]
    pg_rows = {(r[0], r[1], r[2]) for r in pg_admin.execute(W.SQL_PASS_NETWORK, (match["_id"], team))}
    mg_rows = {(d["_id"]["a"], d["_id"]["b"], d["n"]) for d in mdb.events.aggregate([
        {"$match": {"match_id": match["_id"], "team.id": team, "type": "Pass", "outcome": "Complete"}},
        {"$group": {"_id": {"a": "$player.id", "b": "$pass.recipient.id"}, "n": {"$sum": 1}}},
        {"$match": {"n": {"$gte": 3}}}])}
    assert pg_rows == mg_rows and pg_rows


def test_graph_reachability_identical(client):
    d = data(client.get(f"/api/insights/network/{MBAPPE}?depth=2"))
    assert d["postgres"]["reachable"] == d["mongodb"]["reachable"] > 0
    assert d["postgres"]["by_depth"] == d["mongodb"]["by_depth"]


def test_player_documents_match_relational_source(pg_admin, mdb):
    doc = mdb.player_docs.find_one({"_id": MBAPPE})
    row = pg_admin.execute("SELECT name, market_value_eur, (SELECT count(*) FROM transfers WHERE player_id = %s) "
                           "FROM players WHERE player_id = %s", (MBAPPE, MBAPPE)).fetchone()
    assert doc["name"] == row[0] and doc["market"]["current"] == row[1]
    assert len(doc["transfers"]) == row[2]


@pytest.fixture(scope="module")
def bench_ctx(mdb):
    import psycopg

    from app.config import settings
    with psycopg.connect(settings().pg_admin_db_dsn) as conn:
        return W.Context.build(conn, mdb)


@pytest.mark.parametrize("key", [w.key for w in W.WORKLOADS])
def test_every_benchmark_workload_returns_the_same_result(pg_admin, mdb, bench_ctx, key):
    """Equal canonical CONTENT (rows, values and order where order matters), not only equal
    row counts, for several sampled parameters: the engines answer exactly the same question."""
    import random
    w = W.BY_KEY[key]
    rnd = random.Random(1)
    for _ in range(1 if key == "xg_leaders" else 5):
        p = w.params(rnd, bench_ctx)
        pg_result, mongo_result = w.canon_pg(w.pg(pg_admin, p)), w.canon_mongo(w.mongo(mdb, p))
        assert pg_result == mongo_result, f"{key} differs for parameters {p!r}"
        assert pg_result or key in ("zone_count", "graph_2hop")        # a non-empty answer was compared
