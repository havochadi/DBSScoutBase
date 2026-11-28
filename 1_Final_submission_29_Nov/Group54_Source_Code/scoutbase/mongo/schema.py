"""MongoDB collection definitions: JSON-Schema validators, index specifications and the
privileges of the two application accounts.

Kept in one module so the loader, the tests and the report all use the same
source of truth for the document model.

Schema evolution: validators are strict (validationLevel "strict", validationAction
"error"). apply_validators() creates the collections or, for existing ones, replaces the
rules with collMod (needs the admin account), so a changed rule can be applied to a live
database once its documents conform; otherwise rebuild with `python -m etl.load_mongo
--reset`. The StatsBomb event types are an explicit enum: a new type in a future data
release is rejected at load time (not silently stored) until it is added to EVENT_TYPES.
"""
from __future__ import annotations

from pymongo import ASCENDING, DESCENDING, GEO2D, TEXT, IndexModel

NUM = ["double", "int", "long", "decimal"]

# every event type in the StatsBomb open data this project loads (v4 specification)
EVENT_TYPES = [
    "50/50", "Bad Behaviour", "Ball Receipt*", "Ball Recovery", "Block", "Carry", "Clearance", "Dispossessed",
    "Dribble", "Dribbled Past", "Duel", "Error", "Foul Committed", "Foul Won", "Goal Keeper", "Half End",
    "Half Start", "Injury Stoppage", "Interception", "Miscontrol", "Offside", "Own Goal Against", "Own Goal For",
    "Pass", "Player Off", "Player On", "Pressure", "Referee Ball-Drop", "Shield", "Shot", "Starting XI",
    "Substitution", "Tactical Shift",
]

# StatsBomb pitch: x 0-120 along the length, y 0-80 across
PITCH_POINT = {"bsonType": "array", "minItems": 2, "maxItems": 2, "additionalItems": False,
               "items": [{"bsonType": NUM, "minimum": 0, "maximum": 120},
                         {"bsonType": NUM, "minimum": 0, "maximum": 80}]}
TEAM_REF = {"bsonType": "object", "required": ["id", "name"],
            "properties": {"id": {"bsonType": "int"}, "name": {"bsonType": "string", "minLength": 1}}}


def _payload_rule(event_type: str, required: list[str], payload: str | None) -> dict:
    """'not this type, or carries its payload' - JSON Schema without if/then."""
    rule: dict = {"required": required}
    if payload:
        rule["properties"] = {payload: {"bsonType": "object"}}
    return {"anyOf": [{"properties": {"type": {"not": {"enum": [event_type]}}}}, rule]}


EVENT_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["_id", "match_id", "idx", "period", "minute", "second", "type", "team", "comp"],
        "properties": {
            "_id": {"bsonType": "string", "description": "StatsBomb event UUID"},
            "match_id": {"bsonType": "int"},
            "idx": {"bsonType": "int", "minimum": 1},
            "period": {"bsonType": "int", "minimum": 1, "maximum": 5},
            # 150, not 120: penalty shoot-outs (period 5) run past minute 130
            "minute": {"bsonType": "int", "minimum": 0, "maximum": 150},
            "second": {"bsonType": "int", "minimum": 0, "maximum": 59},
            "type": {"enum": EVENT_TYPES},
            "comp": {"bsonType": "string"},
            "team": TEAM_REF,
            "possession_team": TEAM_REF,
            "player": {
                "bsonType": "object", "required": ["id", "name"],
                "properties": {"id": {"bsonType": "int"}, "name": {"bsonType": "string"},
                               "tm_id": {"bsonType": ["int", "null"]}},
            },
            "loc": PITCH_POINT,
            "end_loc": PITCH_POINT,
            "xg": {"bsonType": NUM, "minimum": 0, "maximum": 1},
            "outcome": {"bsonType": "string"},
            "is_goal": {"bsonType": "bool"},
        },
        "allOf": [
            _payload_rule("Shot", ["loc", "end_loc", "xg", "outcome", "is_goal", "shot"], "shot"),
            _payload_rule("Pass", ["loc", "end_loc", "outcome", "pass"], "pass"),
            _payload_rule("Carry", ["loc", "end_loc", "carry"], "carry"),
            # expected goals only make sense on shots
            {"anyOf": [{"properties": {"type": {"enum": ["Shot"]}}}, {"not": {"required": ["xg"]}}]},
        ],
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
        # every field the authorisation filter (_visible) and the edit filter read is required
        "required": ["player", "author", "overall", "verdict", "summary", "visibility", "source", "version",
                     "revisions", "created_at", "updated_at"],
        "properties": {
            "player": {"bsonType": "object", "required": ["tm_id", "name"],
                       "properties": {"tm_id": {"bsonType": "int"}, "name": {"bsonType": "string"},
                                      "deleted_at": {"bsonType": "date"}}},
            "author": {"bsonType": "object", "required": ["user_id", "username"],
                       "properties": {"user_id": {"bsonType": "int"},
                                      "username": {"bsonType": "string", "minLength": 1},
                                      # the author's (verified) club: whose staff may read a team report
                                      "club_id": {"bsonType": ["int", "null"]}}},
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
            "version": {"bsonType": "int", "minimum": 1},
            "revisions": {"bsonType": "array", "maxItems": 20, "items": {
                "bsonType": "object", "required": ["at", "by", "version", "previous"],
                "properties": {"at": {"bsonType": "date"}, "by": {"bsonType": "string"},
                               "version": {"bsonType": "int"}, "previous": {"bsonType": "object"}}}},
            "idempotency": {"bsonType": "object", "required": ["key", "hash"],
                            "properties": {"key": {"bsonType": "string", "minLength": 8, "maxLength": 100},
                                           "hash": {"bsonType": "string"}}},
            "created_at": {"bsonType": "date"},
            "updated_at": {"bsonType": "date"},
        },
    }
}

ACTIVITY_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["ts", "action", "audience"],
        # a club entry must say which club may see it
        "anyOf": [{"properties": {"audience": {"enum": ["public", "private"]}}}, {"required": ["club_id"]}],
        "properties": {
            "ts": {"bsonType": "date"},
            "action": {"bsonType": "string"},
            # public: everyone; club: that club's verified staff; private: the user (admins see all)
            "audience": {"enum": ["public", "club", "private"]},
            "club_id": {"bsonType": "int"},
            "user": {"bsonType": ["string", "null"]},
            "details": {"bsonType": "object"},
        },
    }
}

# Model registry: one document per trained version of the AI fair-value model (ml/train.py).
# The nested, version-specific shape (parameters, per-group metrics, importances, calibration)
# is why this lives in MongoDB; the predictions themselves are rows in PostgreSQL ai_valuations.
METRICS = {"bsonType": "object", "required": ["r2_log", "median_ape"],
           "properties": {"r2_log": {"bsonType": NUM, "maximum": 1}, "median_ape": {"bsonType": NUM, "minimum": 0}}}
MODEL_VALIDATOR = {
    "$jsonSchema": {
        "bsonType": "object",
        "required": ["_id", "name", "active", "created_at", "algorithm", "training", "metrics", "baselines",
                     "feature_importance"],
        "properties": {
            "_id": {"bsonType": "string", "pattern": r"^[a-z-]+-\d{8}-\d{6}$"},
            "name": {"bsonType": "string"},
            "active": {"bsonType": "bool"},
            "created_at": {"bsonType": "date"},
            "algorithm": {"bsonType": "object", "required": ["type", "params"]},
            "training": {"bsonType": "object", "required": ["rows", "features", "folds"],
                         "properties": {"rows": {"bsonType": "int", "minimum": 100},
                                        "features": {"bsonType": "array", "minItems": 1,
                                                     "items": {"bsonType": "string"}},
                                        "folds": {"bsonType": "int", "minimum": 2}}},
            "metrics": METRICS,
            "baselines": {"bsonType": "object", "additionalProperties": METRICS},
            "feature_importance": {"bsonType": "array", "items": {
                "bsonType": "object", "required": ["feature", "importance"],
                "properties": {"feature": {"bsonType": "string"}, "importance": {"bsonType": NUM}}}},
        },
    }
}

VALIDATORS = {"events": EVENT_VALIDATOR, "matches": MATCH_VALIDATOR, "scouting_reports": REPORT_VALIDATOR,
              "activity_feed": ACTIVITY_VALIDATOR, "ml_models": MODEL_VALIDATOR}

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
        IndexModel([("author.club_id", ASCENDING), ("visibility", ASCENDING), ("updated_at", DESCENDING)],
                   name="club_visibility_updated"),
        IndexModel([("tags", ASCENDING)], name="tags"),
        IndexModel([("verdict", ASCENDING), ("overall", DESCENDING)], name="verdict_overall"),
        # a retried POST with the same Idempotency-Key finds the report it already created
        IndexModel([("author.user_id", ASCENDING), ("idempotency.key", ASCENDING)], name="author_idempotency",
                   unique=True, partialFilterExpression={"idempotency.key": {"$exists": True}}),
    ],
    "ml_models": [
        # at most one active version per model name (partial unique index)
        IndexModel([("name", ASCENDING)], name="one_active_per_name", unique=True,
                   partialFilterExpression={"active": True}),
        IndexModel([("name", ASCENDING), ("created_at", DESCENDING)], name="name_created"),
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

# ------------------------------------------------------------------ application accounts
# Least privilege per component. The web API reads everything but writes only the
# collections users create content in. Only the synchronisation worker may change the
# collections derived from PostgreSQL or from the StatsBomb import.
WEB_ROLE, SYNC_ROLE = "scoutbase_web", "scoutbase_sync"
WEB_WRITES = {"scouting_reports": ["insert", "update", "remove"], "activity_feed": ["insert"],
              "benchmark_runs": ["insert"]}          # runs started from the Benchmark Lab page
SYNC_WRITES = {"player_docs": ["insert", "update", "remove"], "teammate_graph": ["insert", "update", "remove"],
               "events": ["update"], "matches": ["update"], "player_match_stats": ["update"],
               "player_profiles": ["update"], "scouting_reports": ["update"], "activity_feed": ["insert"],
               "sync_state": ["insert", "update"]}
READ_ACTIONS = ["find", "listCollections", "listIndexes", "collStats", "dbStats"]


def role_privileges(db_name: str, writes: dict[str, list[str]]) -> list[dict]:
    return [{"resource": {"db": db_name, "collection": ""}, "actions": READ_ACTIONS},
            *({"resource": {"db": db_name, "collection": coll}, "actions": actions}
              for coll, actions in writes.items())]


def apply_validators(db) -> None:
    """Create the validated collections, or update the rules of existing ones (collMod)."""
    existing = set(db.list_collection_names())
    for name, validator in VALIDATORS.items():
        if name in existing:
            db.command("collMod", name, validator=validator, validationLevel="strict", validationAction="error")
        elif name in CAPPED:
            db.create_collection(name, capped=True, **CAPPED[name], validator=validator,
                                 validationLevel="strict", validationAction="error")
        else:
            db.create_collection(name, validator=validator, validationLevel="strict", validationAction="error")
