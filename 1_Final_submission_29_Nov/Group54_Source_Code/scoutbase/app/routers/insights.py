"""Recruitment evidence: playing-style alternatives (MongoDB similarity, priced from PostgreSQL)
and dressing-room references (recursive CTE over the teammate graph)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.db import Principal, mongo, pg
from app.responses import ok
from app.security import optional_user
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


@router.get("/links/{player_id}")
def squad_links(player_id: int, club: int | None = None, user: Principal = Depends(optional_user)):
    """Dressing-room references: who in a club's squad has played WITH this target (1 hop), or
    with one of his teammates (2 hops)? A recursive CTE walks the teammate graph from the target;
    the result is intersected with the club's current players, and each direct link is explained
    by their overlapping spells at the same club (range && operator)."""
    with pg(user, timeout_ms=20000) as db:
        club_id = club or db.val("SELECT app_home_club()", label="the user's club")
        if club_id is None:
            raise HTTPException(400, "Choose a club (sign in as club staff, or pass ?club=)")
        rows = db.all("""
            SELECT n.player_id, n.depth, n.via, p.name, coalesce(p.position, p.position_group::text) AS position,
                   v.name AS via_name, vc.name AS via_club, r.rating
            FROM teammate_network(%(target)s, 2) n
            JOIN players p ON p.player_id = n.player_id
            LEFT JOIN players v ON v.player_id = n.via AND n.depth = 2
            LEFT JOIN clubs vc ON vc.club_id = v.current_club_id
            LEFT JOIN mv_player_ratings r ON r.player_id = p.player_id
            WHERE n.depth > 0 AND p.current_club_id = %(club)s
            ORDER BY n.depth, r.rating DESC NULLS LAST""", {"target": player_id, "club": club_id},
                      label="teammate_network() (recursive CTE) intersected with the club's squad")
        for r in rows:
            if r["depth"] == 1:
                r["shared"] = db.all("""
                    SELECT DISTINCT c.name, greatest(lower(s1.during), lower(s2.during)) AS since,
                           least(coalesce(upper(s1.during), data_as_of()), coalesce(upper(s2.during), data_as_of())) AS until
                    FROM player_club_spells s1
                    JOIN player_club_spells s2 ON s2.club_id = s1.club_id AND s2.during && s1.during
                    JOIN clubs c ON c.club_id = s1.club_id
                    WHERE s1.player_id = %s AND s2.player_id = %s AND NOT c.is_pseudo
                    ORDER BY since DESC LIMIT 2""", (player_id, r["player_id"]),
                                     label="where they played together: overlapping date ranges (&&)")
        target = db.one("SELECT player_id, name FROM players WHERE player_id = %s", (player_id,), label="target")
    return ok({"target": target, "club_id": club_id, "links": rows})
