"""Platform metadata: row counts across both databases, versions, data snapshot date, AI model."""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app import activity, sync
from app.db import Principal, mongo, pg
from app.responses import ok
from app.security import optional_user

router = APIRouter(prefix="/api", tags=["meta"])

PG_TABLES = ["players", "clubs", "competitions", "transfers", "market_valuations", "player_season_stats",
             "injuries", "teammate_links", "player_club_spells", "national_team_careers", "club_seasons",
             "ai_valuations"]
MONGO_COLLECTIONS = ["events", "matches", "player_match_stats", "player_profiles", "player_docs",
                     "teammate_graph", "scouting_reports", "ml_models"]


@router.get("/meta")
def meta():
    with pg() as db:
        counts = db.all("""
            SELECT c.relname AS name, greatest(c.reltuples, 0)::bigint AS approx_rows
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public' AND c.relname = ANY(%s)
            UNION ALL
            SELECT 'market_valuations', sum(greatest(c.reltuples, 0))::bigint
            FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
            WHERE i.inhparent = 'market_valuations'::regclass""", (PG_TABLES,), label="table row estimates")
        info = db.one("""SELECT current_setting('server_version') AS version, data_as_of() AS data_as_of,
                                pg_size_pretty(pg_database_size(current_database())) AS size,
                                (SELECT value FROM app_settings WHERE key = 'ai_model_version') AS ai_model""",
                      label="server info")
        sync_status = sync.status(db)
    pg_counts = {r["name"]: r["approx_rows"] for r in counts if r["approx_rows"]}
    m = mongo()
    mongo_counts = {c: m.db[c].estimated_document_count() for c in MONGO_COLLECTIONS}
    mstats = m.db.command("dbStats")
    full = m.db.sync_state.find_one({"_id": "full_refresh"}, {"_id": 0, "at": 1})
    sync_status["last_full_refresh"] = full["at"] if full else None
    return ok({
        "postgres": {"version": info["version"], "size": info["size"], "rows": pg_counts,
                     "total_rows": sum(pg_counts.values())},
        "mongodb": {"version": m.db.client.server_info()["version"], "documents": mongo_counts,
                    "total_documents": sum(mongo_counts.values()),
                    "storage_mb": round(mstats["storageSize"] / 1e6), "data_mb": round(mstats["dataSize"] / 1e6)},
        "data_as_of": info["data_as_of"],
        "ai_model": info["ai_model"],
        # MongoDB's copies of PostgreSQL data (player_docs, teammate_graph) are current when nothing is pending
        "sync": sync_status,
    })


@router.get("/activity")
def recent_activity(limit: int = 12, user: Principal = Depends(optional_user)):
    rows = mongo().find("activity_feed", activity.visible_filter(user),
                        {"_id": 0, "ts": 1, "user": 1, "action": 1, "audience": 1, "details": 1},
                        sort=[("$natural", -1)], limit=min(limit, 50),
                        label="activity feed: public entries + your own ($natural = insertion order)")
    return ok(rows)


@router.get("/health")
def health():
    with pg() as db:
        db.val("SELECT 1", label="ping")
    mongo().db.command("ping")
    return ok({"postgres": "up", "mongodb": "up"})
