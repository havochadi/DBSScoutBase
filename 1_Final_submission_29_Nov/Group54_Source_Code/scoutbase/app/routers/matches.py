"""Match centre - StatsBomb event data served from MongoDB."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from app.db import mongo, pg
from app.responses import ok
from mongo import pipelines as P

router = APIRouter(prefix="/api", tags=["matches"])

EVENT_TYPES = ["Pass", "Carry", "Shot", "Pressure", "Ball Recovery", "Duel", "Clearance", "Block",
               "Interception", "Dribble", "Miscontrol", "Foul Committed", "Foul Won", "Dispossessed",
               "Goal Keeper", "Ball Receipt*"]
LEADER_METRICS = ["goals", "np_goals", "xg", "np_xg", "assists", "xa", "shots", "key_passes",
                  "progressive_passes", "progressive_carries", "passes_into_box", "dribbles_won", "pressures",
                  "tackles_won", "interceptions", "recoveries", "clearances", "aerials_won", "saves", "touches"]


@router.get("/competitions")
def competitions():
    m = mongo()
    comps = m.find("competitions", {}, sort=[("_id", 1)], label="competitions")
    counts = {r["_id"]: r for r in m.agg("matches", [
        {"$group": {"_id": "$competition.key", "matches": {"$sum": 1},
                    "goals": {"$sum": {"$add": ["$home.score", "$away.score"]}},
                    "xg": {"$sum": {"$add": ["$home.stats.xg", "$away.stats.xg"]}}}}],
        label="matches/goals/xG per competition ($group)")}
    for c in comps:
        c.update({k: v for k, v in counts.get(c["_id"], {}).items() if k != "_id"})
    return ok(comps)


@router.get("/matches")
def list_matches(competition: str | None = Query(None, max_length=12), team: str | None = Query(None, max_length=40),
                 tag: str | None = Query(None, max_length=20)):
    flt: dict = {}
    if competition:
        flt["competition.key"] = competition
    if team:
        flt["$or"] = [{"home.name": team}, {"away.name": team}]
    if tag:
        flt["tags"] = tag
    rows = mongo().find("matches", flt,
                        {"date": 1, "stage": 1, "competition": 1, "tags": 1, "stadium.name": 1,
                         "home.name": 1, "home.score": 1, "home.stats": 1, "home.team_id": 1,
                         "away.name": 1, "away.score": 1, "away.stats": 1, "away.team_id": 1},
                        sort=[("date", -1)], label="match list (index competition.key + date)")
    return ok(rows)


@router.get("/matches/{match_id}")
def match(match_id: int):
    m = mongo()
    doc = m.one("matches", {"_id": match_id}, label="match document (lineups embedded)")
    if not doc:
        raise HTTPException(404, "Match not found")
    key_events = m.find("events", {"match_id": match_id, "$or": [
        {"type": "Shot", "is_goal": True}, {"type": "Own Goal Against"},
        {"type": "Bad Behaviour", "bad_behaviour.card": {"$exists": True}},
        {"type": "Foul Committed", "foul_committed.card": {"$exists": True}},
        {"type": "Substitution"}]},
        {"type": 1, "minute": 1, "second": 1, "period": 1, "team": 1, "player": 1, "xg": 1,
         "substitution.replacement": 1, "bad_behaviour.card": 1, "foul_committed.card": 1, "shot.type": 1},
        sort=[("period", 1), ("minute", 1), ("second", 1)], label="key events: goals, cards, subs")
    return ok({"match": doc, "key_events": key_events})


@router.get("/matches/{match_id}/shots")
def shots(match_id: int):
    rows = mongo().find("events", {"match_id": match_id, "type": "Shot", "period": {"$lt": 5}},
                        {"period": 1, "minute": 1, "second": 1, "team": 1, "player": 1, "loc": 1, "end_loc": 1,
                         "xg": 1, "outcome": 1, "is_goal": 1, "penalty": 1, "shot.body_part": 1,
                         "shot.technique": 1, "shot.type": 1, "shot.freeze_frame": 1, "play_pattern": 1},
                        sort=[("period", 1), ("minute", 1), ("second", 1)],
                        label="shots incl. embedded freeze-frame arrays")
    return ok(rows)


@router.get("/matches/{match_id}/passnetwork")
def pass_network(match_id: int, team_id: int):
    m = mongo()
    first_sub = m.find("events", {"match_id": match_id, "team.id": team_id, "type": "Substitution"},
                       {"minute": 1}, sort=[("minute", 1)], limit=1, label="first substitution")
    until = first_sub[0]["minute"] if first_sub else 200
    res = m.agg("events", P.pass_network(match_id, team_id, until), label="pass network ($facet: nodes + edges)")
    out = res[0] if res else {"nodes": [], "edges": []}
    out["until_minute"] = until
    return ok(out)


@router.get("/matches/{match_id}/heatmap")
def match_heatmap(match_id: int, team_id: int | None = None, player_id: int | None = None,
                  type: str | None = Query(None, max_length=30)):
    flt: dict = {"match_id": match_id}
    if team_id:
        flt["team.id"] = team_id
    if player_id:
        flt["player.id"] = player_id
    if type:
        flt["type"] = type
    return ok(mongo().agg("events", P.heatmap(flt), label="heatmap (bin locations with $floor/$group)"))


@router.get("/matches/{match_id}/events")
def match_events(match_id: int, type: str | None = Query(None, max_length=30), player_id: int | None = None,
                 limit: int = Query(300, le=3000)):
    flt: dict = {"match_id": match_id}
    if type:
        flt["type"] = type
    if player_id:
        flt["player.id"] = player_id
    rows = mongo().find("events", flt, {"_id": 1, "idx": 1, "type": 1, "minute": 1, "second": 1, "period": 1,
                                        "team.name": 1, "player": 1, "loc": 1, "end_loc": 1, "outcome": 1,
                                        "xg": 1, "progressive": 1, "key_pass": 1},
                        sort=[("idx", 1)], limit=limit, label="event stream (index match_id + idx)")
    return ok(rows)


@router.get("/zone")
def zone_query(x1: float = Query(ge=0, le=120), y1: float = Query(ge=0, le=80),
               x2: float = Query(ge=0, le=120), y2: float = Query(ge=0, le=80),
               types: str = Query("Shot", max_length=200), competition: str | None = Query(None, max_length=12),
               match_id: int | None = None, team_id: int | None = None, player_id: int | None = None,
               sample: int = Query(1500, le=5000)):
    """Pitch-zone query: every event of the chosen types inside a rectangle ($geoWithin on a 2d index)."""
    type_list = [t for t in types.split(",") if t in EVENT_TYPES]
    if not type_list:
        raise HTTPException(400, "Choose at least one valid event type")
    flt: dict = {"loc": {"$geoWithin": {"$box": [[min(x1, x2), min(y1, y2)], [max(x1, x2), max(y1, y2)]]}},
                 "type": {"$in": type_list}}
    if competition:
        flt["comp"] = competition
    if match_id:
        flt["match_id"] = match_id
    if team_id:
        flt["team.id"] = team_id
    if player_id:
        flt["player.id"] = player_id
    res = mongo().agg("events", [
        {"$match": flt},
        {"$facet": {
            "by_type": [{"$group": {"_id": {"type": "$type", "outcome": "$outcome"}, "n": {"$sum": 1},
                                    "xg": {"$sum": {"$ifNull": ["$xg", 0]}}}}, {"$sort": {"n": -1}}],
            "top_players": [{"$match": {"player": {"$exists": True}}},
                            {"$group": {"_id": "$player.id", "name": {"$first": "$player.name"},
                                        "tm_id": {"$first": "$player.tm_id"}, "n": {"$sum": 1}}},
                            {"$sort": {"n": -1}}, {"$limit": 10}],
            # a random sample, not the first N in index order (which would all sit at the zone's left edge)
            "points": [{"$sample": {"size": sample}},
                       {"$project": {"_id": 0, "loc": 1, "end_loc": 1, "type": 1, "outcome": 1, "xg": 1}}],
            "total": [{"$count": "n"}],
        }},
    ], label="zone query: $geoWithin $box (2d index) + $facet")
    out = res[0] if res else {}
    out["total"] = out.get("total", [{"n": 0}])[0]["n"] if out.get("total") else 0
    return ok(out)


@router.get("/leaders")
def leaders(metric: str = Query("xg"), competition: str | None = Query(None, max_length=12),
            per90: bool = False, min_minutes: int = Query(270, ge=0, le=5000),
            group: Literal["GK", "DEF", "MID", "ATT"] | None = None, limit: int = Query(20, le=100)):
    if metric not in LEADER_METRICS:
        raise HTTPException(400, f"metric must be one of {LEADER_METRICS}")
    match: dict = {"minutes": {"$gt": 0}}
    if competition:
        match["competition"] = competition
    if group:
        match["group"] = group
    value = {"$divide": [{"$multiply": [f"$total", 90]}, "$minutes"]} if per90 else "$total"
    rows = mongo().agg("player_match_stats", [
        {"$match": match},
        {"$group": {"_id": "$player.id", "name": {"$first": "$player.name"}, "tm_id": {"$first": "$player.tm_id"},
                    "team": {"$last": "$team.name"}, "minutes": {"$sum": "$minutes"}, "matches": {"$sum": 1},
                    "total": {"$sum": f"$stats.{metric}"}}},
        {"$match": {"minutes": {"$gte": min_minutes}}},
        {"$project": {"name": 1, "tm_id": 1, "team": 1, "minutes": 1, "matches": 1, "total": 1, "value": value}},
        {"$sort": {"value": -1}},
        {"$limit": limit},
    ], label=f"leaderboard: {metric}{' per 90' if per90 else ''} ($group/$project/$sort)")
    names = _tm_names([r["tm_id"] for r in rows if r.get("tm_id")])
    for r in rows:
        r["sb_name"] = r["name"]
        r["name"] = names.get(r.get("tm_id"), r["name"])
    return ok(rows)


def _tm_names(ids: list[int]) -> dict[int, str]:
    """Cross-database enrichment: prefer the Transfermarkt display name for linked players."""
    if not ids:
        return {}
    with pg() as db:
        return {r["player_id"]: r["name"] for r in db.all(
            "SELECT player_id, name FROM players WHERE player_id = ANY(%s)", (ids,),
            label="display names for linked players (cross-DB)")}


@router.get("/sbplayers/{sb_id}")
def sb_player(sb_id: int):
    m = mongo()
    prof = m.one("player_profiles", {"_id": sb_id}, label="event profile")
    if not prof:
        raise HTTPException(404, "No event data for this player")
    shots = m.find("events", {"player.id": sb_id, "type": "Shot", "period": {"$lt": 5}},
                   {"loc": 1, "end_loc": 1, "xg": 1, "outcome": 1, "match_id": 1, "minute": 1, "penalty": 1},
                   label="shot map")
    games = m.find("player_match_stats", {"player.id": sb_id}, sort=[("date", -1)], label="match log")
    return ok({"profile": prof, "shots": shots, "matches": games})


@router.get("/sbplayers/{sb_id}/heatmap")
def sb_heatmap(sb_id: int, type: str | None = Query(None, max_length=30)):
    flt: dict = {"player.id": sb_id}
    if type:
        flt["type"] = type
    return ok(mongo().agg("events", P.heatmap(flt), label="career heatmap ($floor/$group)"))
