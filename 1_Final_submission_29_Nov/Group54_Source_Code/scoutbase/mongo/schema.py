"""MongoDB collection definitions: JSON-Schema validators and index specifications.

Kept in one module so the loader, the tests and the report all use the same
source of truth for the document model.
"""
from __future__ import annotations

from pymongo import ASCENDING, DESCENDING, GEO2D, TEXT, IndexModel

NUM = ["double", "int", "long", "decimal"]

EVENT_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["_id", "match_id", "idx", "period", "minute", "second", "type", "team"],
        "properties": {
            "_id": {"bsonType": "string", "description": "StatsBomb event UUID"},
            "match_id": {"bsonType": "int"},
            "idx": {"bsonType": "int", "minimum": 1},
            "period": {"bsonType": "int", "minimum": 1, "maximum": 5},
            # 150, not 120: penalty shoot-outs (period 5) run past minute 130
            "minute": {"bsonType": "int", "minimum": 0, "maximum": 150},
            "second": {"bsonType": "int", "minimum": 0, "maximum": 59},
            "type": {"bsonType": "string"},
            "team": {"bsonType": "object", "required": ["id", "name"]},
            "player": {
                "bsonType": "object", "required": ["id", "name"],
                "properties": {"id": {"bsonType": "int"}, "name": {"bsonType": "string"},
                               "tm_id": {"bsonType": ["int", "null"]}},
            },
            "loc": {"bsonType": "array", "minItems": 2, "maxItems": 2,
                    "items": {"bsonType": NUM, "minimum": 0, "maximum": 120}},
            "end_loc": {"bsonType": "array", "minItems": 2, "maxItems": 2},
            "xg": {"bsonType": NUM, "minimum": 0, "maximum": 1},
            "outcome": {"bsonType": "string"},
        },
    }
}

MATCH_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["_id", "competition", "date", "home", "away"],
        "properties": {
            "_id": {"bsonType": "int"},
            "date": {"bsonType": "string", "pattern": r"^\d{4}-\d{2}-\d{2}$"},
            "competition": {"bsonType": "object", "required": ["key", "name", "season"]},
            "home": {"bsonType": "object", "required": ["team_id", "name", "lineup"],
                     "properties": {"lineup": {"bsonType": "array", "maxItems": 40}}},
            "away": {"bsonType": "object", "required": ["team_id", "name", "lineup"],
                     "properties": {"lineup": {"bsonType": "array", "maxItems": 40}}},
        },
    }
}

REPORT_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["player", "author", "overall", "verdict", "summary", "created_at"],
        "properties": {
            "player": {"bsonType": "object", "required": ["tm_id", "name"],
                       "properties": {"tm_id": {"bsonType": "int"}, "name": {"bsonType": "string"}}},
            "author": {"bsonType": "object", "required": ["user_id", "username"]},
            "overall": {"bsonType": "int", "minimum": 1, "maximum": 10},
            "potential": {"bsonType": "int", "minimum": 1, "maximum": 10},
            "verdict": {"enum": ["Sign", "Monitor", "Pass"]},
            "summary": {"bsonType": "string", "minLength": 10, "maxLength": 4000},
            "strengths": {"bsonType": "array", "maxItems": 10, "items": {"bsonType": "string", "maxLength": 80}},
            "weaknesses": {"bsonType": "array", "maxItems": 10, "items": {"bsonType": "string", "maxLength": 80}},
            "tags": {"bsonType": "array", "maxItems": 15, "items": {"bsonType": "string", "maxLength": 30}},
            "ratings": {"bsonType": "object",
                        "additionalProperties": {"bsonType": "int", "minimum": 1, "maximum": 10}},
            "matches_watched": {"bsonType": "array", "maxItems": 50},
            "visibility": {"enum": ["private", "team"]},
            "source": {"enum": ["manual", "auto-draft"]},
            "revisions": {"bsonType": "array", "maxItems": 20},
            "created_at": {"bsonType": "date"},
            "updated_at": {"bsonType": "date"},
        },
    }
}

INDEXES: dict[str, list[IndexModel]] = {
    "events": [
        IndexModel([("match_id", ASCENDING), ("idx", ASCENDING)], name="match_idx", unique=True),
        IndexModel([("match_id", ASCENDING), ("type", ASCENDING)], name="match_type"),
        IndexModel([("player.id", ASCENDING), ("type", ASCENDING)], name="player_type"),
        IndexModel([("player.tm_id", ASCENDING), ("type", ASCENDING)], name="tm_player_type",
                   partialFilterExpression={"player.tm_id": {"$exists": True}}),
        IndexModel([("team.id", ASCENDING), ("type", ASCENDING)], name="team_type"),
        IndexModel([("comp", ASCENDING), ("type", ASCENDING)], name="comp_type"),
        # 2d index over pitch coordinates (0..120 x 0..80) compounded with the event type
        IndexModel([("loc", GEO2D), ("type", ASCENDING)], name="loc_2d_type", min=-1, max=121, bits=26),
        # B-tree on array positions: mirrors PostgreSQL's (type, x, y); the planner picks it for
        # rectangle queries that also filter on type (see the benchmark discussion)
        IndexModel([("type", ASCENDING), ("loc.0", ASCENDING), ("loc.1", ASCENDING)], name="type_x_y"),
        # partial index: only shots, ordered by chance quality
        IndexModel([("xg", DESCENDING)], name="shots_by_xg", partialFilterExpression={"type": "Shot"}),
    ],
    "matches": [
        IndexModel([("competition.key", ASCENDING), ("date", ASCENDING)], name="comp_date"),
        IndexModel([("home.team_id", ASCENDING)], name="home_team"),
        IndexModel([("away.team_id", ASCENDING)], name="away_team"),
        # multikey indexes on arrays of embedded lineup documents
        IndexModel([("home.lineup.player_id", ASCENDING)], name="home_lineup_player"),
        IndexModel([("away.lineup.player_id", ASCENDING)], name="away_lineup_player"),
    ],
    "player_match_stats": [
        IndexModel([("player.id", ASCENDING), ("date", DESCENDING)], name="player_date"),
        IndexModel([("player.tm_id", ASCENDING)], name="tm_player"),
        IndexModel([("match_id", ASCENDING)], name="match"),
        IndexModel([("competition", ASCENDING), ("stats.xg", DESCENDING)], name="comp_xg"),
    ],
    "player_profiles": [
        IndexModel([("tm_id", ASCENDING)], name="tm_id"),
        IndexModel([("group", ASCENDING), ("minutes", DESCENDING)], name="group_minutes"),
        IndexModel([("competitions", ASCENDING)], name="competitions"),
    ],
    "scouting_reports": [
        IndexModel([("summary", TEXT), ("strengths", TEXT), ("weaknesses", TEXT), ("tags", TEXT),
                    ("player.name", TEXT)], name="report_text",
                   weights={"player.name": 10, "tags": 5, "strengths": 3, "weaknesses": 3, "summary": 1},
                   default_language="english"),
        IndexModel([("player.tm_id", ASCENDING), ("created_at", DESCENDING)], name="player_created"),
        IndexModel([("author.user_id", ASCENDING), ("updated_at", DESCENDING)], name="author_updated"),
        IndexModel([("tags", ASCENDING)], name="tags"),
        IndexModel([("verdict", ASCENDING), ("overall", DESCENDING)], name="verdict_overall"),
    ],
    "player_docs": [
        IndexModel([("club.id", ASCENDING)], name="club"),
        # same accent-free, lower-case text as PostgreSQL's players.search_text; an unanchored regex
        # can scan this index's keys instead of whole documents
        IndexModel([("search", ASCENDING)], name="search"),
        IndexModel([("market.current", DESCENDING)], name="value"),
        IndexModel([("position", ASCENDING), ("market.current", DESCENDING)], name="position_value"),
    ],
}

CAPPED = {"activity_feed": {"size": 2 * 1024 * 1024, "max": 5000}}
