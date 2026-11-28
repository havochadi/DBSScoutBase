"""Administration: CRUD on reference data, transfers (stored function), audit log,
maintenance and database introspection. Every endpoint requires the admin role -
and row-level security enforces the same rule again inside PostgreSQL."""
from __future__ import annotations

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app import activity, idempotency, sync
from app.db import Principal, mongo, pg
from app.responses import ok
from app.security import require_role

router = APIRouter(prefix="/api/admin", tags=["admin"])
admin_only = require_role("admin")

POSITIONS = ["Goalkeeper", "Centre-Back", "Left-Back", "Right-Back", "Defensive Midfield", "Central Midfield",
             "Attacking Midfield", "Left Midfield", "Right Midfield", "Left Winger", "Right Winger",
             "Second Striker", "Centre-Forward"]
GROUP_OF = {"Goalkeeper": "Goalkeeper", "Centre-Back": "Defender", "Left-Back": "Defender", "Right-Back": "Defender",
            "Defensive Midfield": "Midfield", "Central Midfield": "Midfield", "Attacking Midfield": "Midfield",
            "Left Midfield": "Midfield", "Right Midfield": "Midfield", "Left Winger": "Attack",
            "Right Winger": "Attack", "Second Striker": "Attack", "Centre-Forward": "Attack"}


class PlayerIn(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    date_of_birth: date
    position: Literal[tuple(POSITIONS)]  # type: ignore[valid-type]
    foot: Literal["left", "right", "both"] | None = None
    height_cm: int | None = Field(None, ge=140, le=215)
    current_club_id: int | None = None
    nationality_id: int
    market_value_eur: int = Field(ge=0, le=500_000_000)
    contract_expires: date | None = None


class PlayerPatch(BaseModel):
    name: str | None = Field(None, min_length=2, max_length=80)
    position: Literal[tuple(POSITIONS)] | None = None  # type: ignore[valid-type]
    foot: Literal["left", "right", "both"] | None = None
    height_cm: int | None = Field(None, ge=140, le=215)
    contract_expires: date | None = None
    agent_id: int | None = None


class TransferIn(BaseModel):
    player_id: int
    to_club_id: int
    transfer_date: date
    fee_eur: int = Field(0, ge=0, le=500_000_000)
    kind: Literal["Transfer", "Loan", "Return from loan"] = "Transfer"
    new_value_eur: int | None = Field(None, ge=0, le=500_000_000)


class ValuationIn(BaseModel):
    player_id: int
    valuation_date: date
    value_eur: int = Field(ge=0, le=500_000_000)


def _plans_flagged(db, player_id: int) -> int:
    """Transfer plans this change made wrong (a planned squad player sold, a target's position
    changed...). A transfer or an edit is allowed, but the plans it affects are flagged, never
    silently changed."""
    return db.val("""SELECT count(*) FROM transfer_plans tp
                     WHERE (EXISTS (SELECT 1 FROM plan_slots ps WHERE ps.plan_id = tp.plan_id AND ps.player_id = %(p)s)
                            OR EXISTS (SELECT 1 FROM plan_departures d WHERE d.plan_id = tp.plan_id AND d.player_id = %(p)s))
                       AND EXISTS (SELECT 1 FROM plan_violations(tp.plan_id) v WHERE v.player_id = %(p)s)""",
                  {"p": player_id}, label="transfer plans this change made wrong (plan_violations())")


@router.post("/players", status_code=201)
def create_player(body: PlayerIn, user: Principal = Depends(admin_only),
                  key: str | None = Depends(idempotency.header)):
    """Multi-table insert in ONE transaction: player + primary citizenship + first valuation."""
    with pg(user) as db:
        replay = idempotency.claim(db, key, "POST /api/admin/players", body.model_dump())
        if replay is not None:
            return ok(replay)
        pid = db.val("""
            INSERT INTO players (player_id, name, date_of_birth, position_group, position, foot, height_cm,
                                 current_club_id, contract_expires, joined_on)
            VALUES (nextval('app_player_id_seq'), %s, %s, %s::position_group, %s, %s::foot_type, %s, %s, %s,
                    data_as_of())
            RETURNING player_id""",
                     (body.name.strip(), body.date_of_birth, GROUP_OF[body.position], body.position, body.foot,
                      body.height_cm, body.current_club_id, body.contract_expires), label="insert player")
        db.exec("INSERT INTO player_citizenships (player_id, country_id, is_primary) VALUES (%s, %s, TRUE)",
                (pid, body.nationality_id), label="insert primary citizenship")
        db.exec("INSERT INTO market_valuations (player_id, valuation_date, value_eur) VALUES (%s, data_as_of(), %s)",
                (pid, body.market_value_eur), label="insert valuation (trigger syncs players.market_value_eur)")
        activity.queue(db, user, "player-created", audience="public", player_id=pid, name=body.name)
        out = {"player_id": pid}
        idempotency.store(db, key, out)
    sync.kick()
    return ok(out)


@router.patch("/players/{player_id}")
def update_player(player_id: int, body: PlayerPatch, user: Principal = Depends(admin_only)):
    fields = {k: v for k, v in body.model_dump().items() if v is not None}
    if "position" in fields:
        fields["position_group"] = GROUP_OF[fields["position"]]
    if not fields:
        raise HTTPException(400, "Nothing to update")
    casts = {"position_group": "::position_group", "foot": "::foot_type"}
    sets = ", ".join(f"{k} = %({k})s{casts.get(k, '')}" for k in fields)   # whitelisted keys
    with pg(user) as db:
        n = db.exec(f"UPDATE players SET {sets} WHERE player_id = %(pid)s", {**fields, "pid": player_id},
                    label="update player (audited by trigger)")
        if not n:
            raise HTTPException(404, "Player not found")
        activity.queue(db, user, "player-updated", audience="public", player_id=player_id, fields=list(fields))
        flagged = _plans_flagged(db, player_id)
    sync.kick()
    return ok({"player_id": player_id, "updated": list(fields), "plans_flagged": flagged})


@router.get("/players/{player_id}/dependents")
def dependents(player_id: int, user: Principal = Depends(admin_only)):
    """What a DELETE would cascade to (foreign keys with ON DELETE CASCADE)."""
    with pg(user) as db:
        row = db.one("""
            SELECT (SELECT count(*) FROM market_valuations WHERE player_id = %(p)s)    AS market_valuations,
                   (SELECT count(*) FROM transfers WHERE player_id = %(p)s)            AS transfers,
                   (SELECT count(*) FROM player_club_spells WHERE player_id = %(p)s)   AS club_spells,
                   (SELECT count(*) FROM player_season_stats WHERE player_id = %(p)s)  AS season_stats,
                   (SELECT count(*) FROM injuries WHERE player_id = %(p)s)             AS injuries,
                   (SELECT count(*) FROM teammate_links WHERE %(p)s IN (player_id, teammate_id)) AS teammate_links,
                   (SELECT count(*) FROM player_citizenships WHERE player_id = %(p)s)  AS citizenships,
                   (SELECT count(*) FROM plan_slots WHERE player_id = %(p)s)           AS plan_places,
                   (SELECT count(*) FROM plan_departures WHERE player_id = %(p)s)      AS plan_departures,
                   (SELECT count(*) FROM targets WHERE player_id = %(p)s)              AS shortlist_entries,
                   (SELECT count(*) FROM ai_valuations WHERE player_id = %(p)s)        AS ai_valuations""",
                     {"p": player_id}, label="rows that ON DELETE CASCADE would remove")
    return ok(row)


@router.delete("/players/{player_id}")
def delete_player(player_id: int, user: Principal = Depends(admin_only)):
    with pg(user) as db:
        n = db.exec("DELETE FROM players WHERE player_id = %s", (player_id,),
                    label="delete player (cascades to 9 child tables; MongoDB follows via the outbox)")
        if not n:
            raise HTTPException(404, "Player not found")
        activity.queue(db, user, "player-deleted", audience="public", player_id=player_id)
    sync.kick()
    return ok({"deleted": player_id})


@router.delete("/clubs/{club_id}")
def delete_club(club_id: int, user: Principal = Depends(admin_only)):
    """Demonstrates ON DELETE RESTRICT: clubs with transfer history cannot be deleted."""
    with pg(user) as db:
        n = db.exec("DELETE FROM clubs WHERE club_id = %s", (club_id,), label="delete club (RESTRICT)")
    if not n:
        raise HTTPException(404, "Club not found")
    return ok({"deleted": club_id})


@router.post("/transfers", status_code=201)
def record_transfer(body: TransferIn, user: Principal = Depends(admin_only)):
    with pg(user) as db:
        tid = db.val("SELECT record_transfer(%s, %s, %s, %s, %s::transfer_kind, %s)",
                     (body.player_id, body.to_club_id, body.transfer_date, body.fee_eur, body.kind,
                      body.new_value_eur),
                     label="record_transfer(): row lock + transfer + spells + player + valuation, atomically")
        row = db.one("SELECT * FROM v_transfer_feed WHERE transfer_id = %s", (tid,), label="new transfer")
        activity.queue(db, user, "transfer-recorded", audience="public", transfer_id=tid, player=row["player_name"],
                       to=row["to_club"], fee=body.fee_eur)
        row["plans_flagged"] = _plans_flagged(db, body.player_id)
    sync.kick()
    return ok(row)


@router.post("/valuations", status_code=201)
def add_valuation(body: ValuationIn, user: Principal = Depends(admin_only)):
    with pg(user) as db:
        db.exec("""INSERT INTO market_valuations (player_id, valuation_date, value_eur) VALUES (%s, %s, %s)
                   ON CONFLICT (player_id, valuation_date) DO UPDATE SET value_eur = EXCLUDED.value_eur""",
                (body.player_id, body.valuation_date, body.value_eur),
                label="upsert valuation (partition routing + sync trigger)")
        row = db.one("SELECT market_value_eur, market_value_date, peak_value_eur FROM players WHERE player_id = %s",
                     (body.player_id,), label="player value after trigger")
        if not row:
            raise HTTPException(404, "Player not found")
        row["partition"] = db.val("""SELECT tableoid::regclass::text FROM market_valuations
                                     WHERE player_id = %s AND valuation_date = %s""",
                                  (body.player_id, body.valuation_date), label="which partition stored the row?")
    sync.kick()
    return ok(row)


@router.post("/refresh")
def refresh(user: Principal = Depends(admin_only)):
    with pg(user, timeout_ms=120000) as db:
        db.exec("CALL refresh_analytics()", label="REFRESH MATERIALIZED VIEW CONCURRENTLY x3")
    return ok({"refreshed": ["mv_player_ratings", "mv_value_momentum"]})


@router.get("/audit")
def audit(table: str | None = Query(None, max_length=40), limit: int = Query(50, le=500),
          user: Principal = Depends(admin_only)):
    with pg(user) as db:
        rows = db.all("""
            SELECT a.audit_id, a.table_name, a.operation, a.row_key, a.old_data, a.new_data, a.changed_at,
                   a.db_user, u.username AS app_user
            FROM audit_log a LEFT JOIN app_users u ON u.user_id = a.app_user_id
            WHERE (%(t)s::text IS NULL OR a.table_name = %(t)s)
            ORDER BY a.changed_at DESC LIMIT %(n)s""", {"t": table, "n": limit},
                      label="audit trail (RLS: admins only)")
    return ok(rows)


@router.get("/activity")
def activity_log(limit: int = Query(40, le=200), user: Principal = Depends(admin_only)):
    rows = mongo().find("activity_feed", {}, sort=[("$natural", -1)], limit=limit,
                        label="capped collection, newest first ($natural order)")
    return ok(rows)


@router.get("/dbstats")
def dbstats(user: Principal = Depends(admin_only)):
    with pg(user) as db:
        tables = db.all("""
            SELECT n.nspname AS schema, c.relname AS table_name,
                   greatest(c.reltuples, 0)::bigint AS approx_rows,
                   pg_total_relation_size(c.oid) AS total_bytes,
                   pg_indexes_size(c.oid) AS index_bytes,
                   (SELECT count(*) FROM pg_index i WHERE i.indrelid = c.oid) AS indexes
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind IN ('r', 'p', 'm') AND n.nspname IN ('public', 'bench')
              AND NOT c.relispartition
            ORDER BY pg_total_relation_size(c.oid) DESC""", label="table sizes (catalog)")
        indexes = db.all("""
            SELECT relname AS table_name, indexrelname AS index_name, idx_scan, idx_tup_read,
                   pg_relation_size(indexrelid) AS bytes
            FROM pg_stat_user_indexes ORDER BY idx_scan DESC NULLS LAST LIMIT 25""",
                         label="index usage statistics")
        cache = db.one("""
            SELECT round(100.0 * sum(blks_hit) / nullif(sum(blks_hit) + sum(blks_read), 0), 2) AS cache_hit_pct,
                   sum(xact_commit) AS commits, sum(xact_rollback) AS rollbacks
            FROM pg_stat_database WHERE datname = current_database()""", label="buffer cache hit ratio")
    m = mongo()
    colls = []
    for name in sorted(m.db.list_collection_names()):
        st = m.db.command("collStats", name)
        colls.append({"collection": name, "count": st.get("count"), "size_bytes": st.get("size"),
                      "storage_bytes": st.get("storageSize"), "index_bytes": st.get("totalIndexSize"),
                      "indexes": st.get("nindexes"), "capped": st.get("capped", False)})
    return ok({"postgres": {"tables": tables, "indexes": indexes, "cache": cache}, "mongodb": colls})


EXPLAINS = {
    "partition_pruning": ("Partition pruning on market_valuations",
                          "SELECT count(*) FROM market_valuations WHERE valuation_date >= DATE '2025-01-01'", ()),
    "trigram_search": ("GIN trigram index for fuzzy search",
                       "SELECT player_id, name FROM players WHERE search_text % 'mbape'", ()),
    "paid_transfers": ("Partial covering index for top fees",
                       "SELECT player_id, fee_eur FROM transfers WHERE season_start = 2024 AND fee_eur > 0 "
                       "ORDER BY fee_eur DESC LIMIT 15", ()),
    "time_machine": ("GiST range index: squad on a date",
                     "SELECT player_id FROM player_club_spells WHERE club_id = 131 AND during @> DATE '2015-06-06'", ()),
    "rls_plans": ("Row-level security predicate injected into the plan", "SELECT * FROM transfer_plans", ()),
    "target_finder": ("Target finder: index scans per eligible position",
                      "SELECT * FROM recruitment_targets(762, 'GK', 40000000, NULL, 30)", ()),
}


@router.get("/explain/{name}")
def explain(name: str, user: Principal = Depends(admin_only)):
    if name.startswith("mongo_"):
        m = mongo()
        if name == "mongo_zone":
            ex = m.db.events.find({"loc": {"$geoWithin": {"$box": [[102, 18], [120, 62]]}}, "type": "Shot"}).explain()
        elif name == "mongo_text":
            ex = m.db.scouting_reports.find({"$text": {"$search": "progressive"}}).explain()
        elif name == "mongo_player":
            ex = m.db.events.find({"player.tm_id": 28003, "type": "Shot"}).explain()
        else:
            raise HTTPException(404, "Unknown plan")
        return ok({"engine": "mongodb", "plan": ex.get("queryPlanner", {}).get("winningPlan"),
                   "stats": {k: ex.get("executionStats", {}).get(k) for k in
                             ("nReturned", "totalKeysExamined", "totalDocsExamined", "executionTimeMillis")}})
    if name not in EXPLAINS:
        raise HTTPException(404, "Unknown plan")
    title, sql, params = EXPLAINS[name]
    with pg(user) as db:
        rows = db.all("EXPLAIN (ANALYZE, BUFFERS, COSTS OFF) " + sql, None, label=f"EXPLAIN {title}")
    return ok({"engine": "postgres", "title": title, "sql": sql,
               "plan": "\n".join(r["QUERY PLAN"] for r in rows)})
