"""Reusable MongoDB aggregation pipelines.

These pipelines run inside the database (aggregation framework), so large
event collections are reduced server-side and only small results travel to
the application. They are written against MongoDB 3.6+ syntax (no $merge /
$setWindowFields) so they run on every server version from 3.6 to 8.x.
"""
from __future__ import annotations

TOUCH_TYPES = ["Pass", "Ball Receipt*", "Carry", "Dribble", "Shot", "Ball Recovery", "Clearance",
               "Interception", "Block", "Miscontrol", "Goal Keeper", "50/50", "Shield"]
TACKLE_WON = ["Won", "Success", "Success In Play", "Success Out"]
SAVE_TYPES = ["Shot Saved", "Shot Saved Off T", "Shot Saved to Post", "Penalty Saved",
              "Penalty Saved to Post", "Save"]
ON_TARGET = ["Goal", "Saved", "Saved To Post", "Saved Off Target"]


def is_type(t: str) -> dict:
    return {"$eq": ["$type", t]}


def count_if(*conds) -> dict:
    cond = conds[0] if len(conds) == 1 else {"$and": list(conds)}
    return {"$sum": {"$cond": [cond, 1, 0]}}


def sum_if(value, *conds) -> dict:
    cond = conds[0] if len(conds) == 1 else {"$and": list(conds)}
    return {"$sum": {"$cond": [cond, value, 0]}}


def truthy(field: str) -> dict:
    return {"$eq": [field, True]}


# ------------------------------------------------------------------ per player/match
PLAYER_MATCH_STATS = [
    {"$match": {"player": {"$exists": True}, "period": {"$lt": 5}}},     # period 5 = penalty shoot-out
    {"$group": {
        "_id": {"match_id": "$match_id", "player_id": "$player.id"},
        "player_name": {"$first": "$player.name"},
        "tm_id": {"$first": "$player.tm_id"},
        "team_id": {"$first": "$team.id"},
        "team": {"$first": "$team.name"},
        "touches": count_if({"$in": ["$type", TOUCH_TYPES]}),
        "passes": count_if(is_type("Pass")),
        "passes_completed": count_if(is_type("Pass"), {"$eq": ["$outcome", "Complete"]}),
        "progressive_passes": count_if(is_type("Pass"), truthy("$progressive")),
        "passes_into_box": count_if(is_type("Pass"), truthy("$into_box")),
        "key_passes": count_if(is_type("Pass"), truthy("$key_pass")),
        "assists": count_if(is_type("Pass"), truthy("$pass.goal_assist")),
        "crosses": count_if(is_type("Pass"), truthy("$pass.cross")),
        "through_balls": count_if(is_type("Pass"), {"$eq": ["$pass.technique", "Through Ball"]}),
        "carries": count_if(is_type("Carry")),
        "progressive_carries": count_if(is_type("Carry"), truthy("$progressive")),
        "shots": count_if(is_type("Shot")),
        "shots_on_target": count_if(is_type("Shot"), {"$in": ["$outcome", ON_TARGET]}),
        "goals": count_if(is_type("Shot"), truthy("$is_goal")),
        "np_goals": count_if(is_type("Shot"), truthy("$is_goal"), {"$ne": ["$penalty", True]}),
        "xg": sum_if({"$ifNull": ["$xg", 0]}, is_type("Shot")),
        "np_xg": sum_if({"$ifNull": ["$xg", 0]}, is_type("Shot"), {"$ne": ["$penalty", True]}),
        "dribbles": count_if(is_type("Dribble")),
        "dribbles_won": count_if(is_type("Dribble"), {"$eq": ["$outcome", "Complete"]}),
        "pressures": count_if(is_type("Pressure")),
        "tackles": count_if(is_type("Duel"), {"$eq": ["$duel.type", "Tackle"]}),
        "tackles_won": count_if(is_type("Duel"), {"$eq": ["$duel.type", "Tackle"]},
                                {"$in": ["$outcome", TACKLE_WON]}),
        "interceptions": count_if(is_type("Interception")),
        "blocks": count_if(is_type("Block")),
        "clearances": count_if(is_type("Clearance")),
        "recoveries": count_if(is_type("Ball Recovery")),
        "aerials_won": count_if({"$or": [truthy("$pass.aerial_won"), truthy("$clearance.aerial_won"),
                                         truthy("$shot.aerial_won"), truthy("$miscontrol.aerial_won")]}),
        "aerials_lost": count_if(is_type("Duel"), {"$eq": ["$duel.type", "Aerial Lost"]}),
        "fouls": count_if(is_type("Foul Committed")),
        "fouled": count_if(is_type("Foul Won")),
        "dispossessed": count_if(is_type("Dispossessed")),
        "miscontrols": count_if(is_type("Miscontrol")),
        "saves": count_if(is_type("Goal Keeper"), {"$in": ["$goalkeeper.type", SAVE_TYPES]}),
    }},
    {"$project": {
        "_id": 1,                                   # compound key {match_id, player_id}
        "match_id": "$_id.match_id",
        "player": {"id": "$_id.player_id", "name": "$player_name", "tm_id": "$tm_id"},
        "team": {"id": "$team_id", "name": "$team"},
        "stats": {k: f"${k}" for k in (
            "touches", "passes", "passes_completed", "progressive_passes", "passes_into_box", "key_passes",
            "assists", "crosses", "through_balls", "carries", "progressive_carries", "shots", "shots_on_target",
            "goals", "np_goals", "xg", "np_xg", "dribbles", "dribbles_won", "pressures", "tackles", "tackles_won",
            "interceptions", "blocks", "clearances", "recoveries", "aerials_won", "aerials_lost", "fouls",
            "fouled", "dispossessed", "miscontrols", "saves")},
    }},
    {"$out": "player_match_stats"},
]

# expected assists: credit each shot's xG to the player who made the key pass
# (self-$lookup on the events collection through the shot's key_pass_id)
EXPECTED_ASSISTS = [
    {"$match": {"type": "Shot", "shot.key_pass_id": {"$exists": True}, "period": {"$lt": 5}}},
    {"$project": {"xg": 1, "key_pass_id": "$shot.key_pass_id"}},
    {"$lookup": {"from": "events", "localField": "key_pass_id", "foreignField": "_id", "as": "kp"}},
    {"$unwind": "$kp"},
    {"$group": {"_id": {"match_id": "$kp.match_id", "player_id": "$kp.player.id"}, "xa": {"$sum": "$xg"}}},
]

# team-level match summary (shots, xG, passing) for every match at once
MATCH_TEAM_SUMMARY = [
    {"$match": {"type": {"$in": ["Pass", "Shot"]}, "period": {"$lt": 5}}},
    {"$group": {
        "_id": {"match_id": "$match_id", "team_id": "$team.id"},
        "passes": count_if(is_type("Pass")),
        "passes_completed": count_if(is_type("Pass"), {"$eq": ["$outcome", "Complete"]}),
        "shots": count_if(is_type("Shot")),
        "on_target": count_if(is_type("Shot"), {"$in": ["$outcome", ON_TARGET]}),
        "xg": sum_if({"$ifNull": ["$xg", 0]}, is_type("Shot")),
        "big_chances": count_if(is_type("Shot"), {"$gte": ["$xg", 0.3]}),
    }},
]


def heatmap(match: dict, cell: float = 10.0) -> list[dict]:
    """Bin event locations into a grid (default 12 x 8 cells of 10 x 10 yards)."""
    return [
        {"$match": {**match, "loc": {"$exists": True}}},
        {"$project": {"cx": {"$floor": {"$divide": [{"$arrayElemAt": ["$loc", 0]}, cell]}},
                      "cy": {"$floor": {"$divide": [{"$arrayElemAt": ["$loc", 1]}, cell]}}}},
        {"$group": {"_id": {"x": "$cx", "y": "$cy"}, "n": {"$sum": 1}}},
        {"$project": {"_id": 0, "x": "$_id.x", "y": "$_id.y", "n": 1}},
    ]


def pass_network(match_id: int, team_id: int, until_minute: int) -> list[dict]:
    """Average positions + pass counts between pairs, computed in ONE query with $facet."""
    base = {"match_id": match_id, "team.id": team_id, "type": "Pass", "outcome": "Complete",
            "minute": {"$lt": until_minute}, "pass.recipient": {"$exists": True}}
    return [
        {"$match": base},
        {"$facet": {
            "nodes": [
                {"$group": {"_id": "$player.id", "name": {"$first": "$player.name"},
                            "x": {"$avg": {"$arrayElemAt": ["$loc", 0]}},
                            "y": {"$avg": {"$arrayElemAt": ["$loc", 1]}},
                            "passes": {"$sum": 1}}},
            ],
            "edges": [
                {"$group": {"_id": {"a": "$player.id", "b": "$pass.recipient.id"}, "n": {"$sum": 1}}},
                {"$match": {"n": {"$gte": 3}}},
                {"$sort": {"n": -1}},
            ],
        }},
    ]


def cosine_similarity(vector: list[float], match: dict, limit: int = 10) -> list[dict]:
    """Cosine similarity computed *inside* MongoDB with $zip + $reduce over stored vectors.
    Stored vectors are L2-normalised, so the dot product equals the cosine."""
    return [
        {"$match": {**match, "vector": {"$exists": True}}},
        {"$project": {
            "name": 1, "tm_id": 1, "group": 1, "position": 1, "minutes": 1, "teams": 1, "competitions": 1,
            "similarity": {"$reduce": {
                "input": {"$zip": {"inputs": ["$vector", {"$literal": vector}]}},
                "initialValue": 0.0,
                "in": {"$add": ["$$value", {"$multiply": [{"$arrayElemAt": ["$$this", 0]},
                                                           {"$arrayElemAt": ["$$this", 1]}]}]},
            }},
        }},
        {"$sort": {"similarity": -1}},
        {"$limit": limit},
    ]
