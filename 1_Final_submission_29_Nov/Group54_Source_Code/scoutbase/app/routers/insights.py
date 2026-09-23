"""Cross-database features: each endpoint combines PostgreSQL and MongoDB."""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Query

from app import sync
from app.db import mongo, pg
from app.responses import ok
from mongo import pipelines as P

router = APIRouter(prefix="/api/insights", tags=["insights"])


@router.get("/similar/{player_id}")
def similar(player_id: int, max_value: int | None = Query(None, ge=0), same_group: bool = True,
            limit: int = Query(10, ge=1, le=30)):
    """'Moneyball' finder: nearest neighbours by playing style (cosine similarity over
    per-90 event vectors, computed in MongoDB) filtered by price (PostgreSQL)."""
    m = mongo()
    me = m.one("player_profiles", {"tm_id": player_id, "vector": {"$exists": True}},
               {"vector": 1, "group": 1, "name": 1, "vector_features": 1}, label="source style vector")
    if not me:
        raise HTTPException(404, "No event-data style profile for this player (needs 270+ StatsBomb minutes)")
    match: dict = {"_id": {"$ne": me["_id"]}, "tm_id": {"$ne": None}, "vector_features": me["vector_features"]}
    if same_group:
        match["group"] = me["group"]
    candidates = m.agg("player_profiles", P.cosine_similarity(me["vector"], match, limit=60),
                       label="cosine similarity in-database ($zip + $reduce dot product)")
    ids = [c["tm_id"] for c in candidates]
    with pg() as db:
        cards = {r["player_id"]: r for r in db.all("""
            SELECT player_id, name, age, position, club_name, league_name, market_value_eur, rating, nationality
            FROM v_player_card WHERE player_id = ANY(%s)""", (ids,), label="prices + cards for candidates (SQL)")}
        me_card = db.one("SELECT market_value_eur, name FROM v_player_card WHERE player_id = %s", (player_id,),
                         label="source player price")
    out = []
    for c in candidates:
        card = cards.get(c["tm_id"])
        if not card or not card["market_value_eur"]:
            continue
        if max_value is not None and card["market_value_eur"] > max_value:
            continue
        out.append({**card, "similarity": round(c["similarity"], 3), "sb_id": c["_id"],
                    "competitions": c.get("competitions"), "minutes": c.get("minutes")})
        if len(out) == limit:
            break
    return ok({"player": {"player_id": player_id, "name": me_card["name"] if me_card else me["name"],
                          "market_value_eur": me_card["market_value_eur"] if me_card else None},
               "features": me["vector_features"], "similar": out})


@router.get("/path")
def teammate_path(source: int = Query(alias="from"), target: int = Query(alias="to")):
    """Six degrees of separation through shared dressing rooms (bidirectional BFS in SQL)."""
    with pg(timeout_ms=20000) as db:
        path = db.val("SELECT teammate_path(%s, %s, 3)", (source, target),
                      label="teammate_path(): bidirectional BFS with two recursive CTEs")
        if not path:
            return ok({"path": None, "hops": None})
        steps = db.all("""
            SELECT u.ord, p.player_id, p.name, p.position, c.name AS club, p.market_value_eur
            FROM unnest(%s::int[]) WITH ORDINALITY AS u(player_id, ord)
            JOIN players p ON p.player_id = u.player_id
            LEFT JOIN clubs c ON c.club_id = p.current_club_id
            ORDER BY u.ord""", (path,), label="resolve path ids (unnest WITH ORDINALITY)")
        # for each hop: the shared club(s) - overlapping spells at the same club (range && operator)
        for a, b in zip(steps, steps[1:]):
            shared = db.all("""
                SELECT DISTINCT c.name, greatest(lower(s1.during), lower(s2.during)) AS since
                FROM player_club_spells s1
                JOIN player_club_spells s2 ON s2.club_id = s1.club_id AND s2.during && s1.during
                JOIN clubs c ON c.club_id = s1.club_id
                WHERE s1.player_id = %s AND s2.player_id = %s AND NOT c.is_pseudo
                ORDER BY since DESC LIMIT 2""", (a["player_id"], b["player_id"]),
                            label="shared clubs: overlapping date ranges (&&)")
            b["via"] = shared
    return ok({"path": steps, "hops": len(steps) - 1})


@router.get("/network/{player_id}")
def network_duel(player_id: int, depth: int = Query(2, ge=1, le=3)):
    """Same graph question answered by both engines: who is within N teammate-hops?
    PostgreSQL: recursive CTE   |   MongoDB: $graphLookup"""
    t = time.perf_counter()
    with pg(timeout_ms=30000) as db:
        sql_rows = db.all("SELECT player_id, depth, via FROM teammate_network(%s, %s) WHERE depth > 0",
                          (player_id, depth), label="recursive CTE (teammate_network)")
    sql_ms = (time.perf_counter() - t) * 1000
    t = time.perf_counter()
    res = mongo().agg("teammate_graph", [
        {"$match": {"_id": player_id}},
        {"$graphLookup": {"from": "teammate_graph", "startWith": "$mates", "connectFromField": "mates",
                          "connectToField": "_id", "as": "reach", "maxDepth": depth - 1, "depthField": "d"}},
        {"$project": {"reach._id": 1, "reach.d": 1, "reach.name": 1}},
    ], label="$graphLookup (teammate_graph)")
    mongo_ms = (time.perf_counter() - t) * 1000
    reach = [r for r in (res[0]["reach"] if res else []) if r["_id"] != player_id]
    by_depth_sql: dict[int, int] = {}
    for r in sql_rows:
        by_depth_sql[r["depth"]] = by_depth_sql.get(r["depth"], 0) + 1
    by_depth_mongo: dict[int, int] = {}
    for r in reach:
        by_depth_mongo[r["d"] + 1] = by_depth_mongo.get(r["d"] + 1, 0) + 1
    # small sample of the ego network for visualisation (depth 1 + strongest depth-2 links)
    first = [r["player_id"] for r in sql_rows if r["depth"] == 1][:30]
    with pg() as db:
        names = {r["player_id"]: r for r in db.all("""
            SELECT player_id, name, position_group, market_value_eur FROM players WHERE player_id = ANY(%s)""",
            (first + [player_id],), label="names for the ego-network sample")}
        sync_status = sync.status(db)
    edges = [{"a": player_id, "b": pid} for pid in first]
    return ok({
        "postgres": {"ms": round(sql_ms, 1), "reachable": len(sql_rows), "by_depth": by_depth_sql},
        # teammate_graph is a copy of teammate_links: the answers can differ while changes are pending
        "mongodb": {"ms": round(mongo_ms, 1), "reachable": len(reach), "by_depth": by_depth_mongo,
                    "copy_current": sync_status["current"]},
        "sample": {"nodes": list(names.values()), "edges": edges, "center": player_id},
    })
