"""Recruitment: the manager's decision workflow.

    squad audit  ->  needs  ->  target finder  ->  shortlist (pipeline)  ->  transfer plan

Squad, needs and targets are PostgreSQL functions over public data (any club can be
analysed, signed in or not). The shortlist is the club's private working list: row-level
security shares it with the club's verified staff, and a state machine in the database
decides who may move a target where.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from app import activity, sync
from app.db import Principal, mongo, pg
from app.responses import ok
from app.routers.scouting import latest_verdicts
from app.security import current_user, optional_user
from mongo import pipelines as P

router = APIRouter(prefix="/api", tags=["recruitment"])

ROLES = Literal["GK", "CB", "LB", "RB", "DM", "CM", "AM", "LW", "RW", "ST"]
STATUSES = Literal["identified", "scouting", "shortlisted", "negotiating", "signed", "rejected"]


def _club(db, user: Principal, club: int | None) -> int:
    """The club to analyse: the one asked for, else the user's own."""
    if club is not None:
        return club
    if user.user_id is not None:
        own = db.val("SELECT app_home_club()", label="the user's club")
        if own is not None:
            return own
    raise HTTPException(400, "Choose a club (sign in as club staff, or pass ?club=)")


# ------------------------------------------------------------------ squad audit + needs
@router.get("/club/squad")
def squad(club: int | None = Query(None, ge=1), user: Principal = Depends(optional_user)):
    with pg(user) as db:
        club_id = _club(db, user, club)
        info = db.one("""SELECT c.club_id, c.name, c.league_id, l.name AS league_name, l.tier, co.name AS country,
                                c.logo_url, data_as_of() AS data_as_of
                         FROM clubs c LEFT JOIN competitions l ON l.competition_id = c.league_id
                         LEFT JOIN countries co ON co.country_id = c.country_id WHERE c.club_id = %s""",
                      (club_id,), label="club")
        if not info:
            raise HTTPException(404, "Club not found")
        players = db.all("SELECT * FROM club_squad(%s)", (club_id,),
                         label="club_squad(): audit of every contracted player (flags, AI value, form)")
        summary = db.one("""
            SELECT count(*) FILTER (WHERE loaned_out_to IS NULL)                         AS first_team,
                   count(*) FILTER (WHERE loaned_out_to IS NOT NULL)                     AS loaned_out,
                   sum(market_value_eur) FILTER (WHERE loaned_out_to IS NULL)            AS squad_value_eur,
                   sum(ai_value_eur) FILTER (WHERE loaned_out_to IS NULL)                AS ai_value_eur,
                   round(avg(age) FILTER (WHERE loaned_out_to IS NULL), 1)               AS avg_age,
                   -- age weighted by how much each player actually started: the age of the team that plays
                   round(sum(age * starts_last)::numeric / nullif(sum(starts_last), 0), 1) AS avg_age_weighted,
                   count(*) FILTER (WHERE contract_months <= 12)                         AS expiring_12m,
                   count(*) FILTER (WHERE age >= 31 AND loaned_out_to IS NULL)           AS over_31,
                   count(*) FILTER (WHERE currently_injured)                             AS injured,
                   count(*) FILTER (WHERE value_verdict = 'overvalued')                  AS overvalued,
                   count(*) FILTER (WHERE value_verdict = 'undervalued')                 AS undervalued
            FROM club_squad(%s)""", (club_id,), label="squad KPIs (FILTER aggregates over the audit)")
    return ok({"club": info, "summary": summary, "players": players})


@router.get("/club/needs")
def needs(club: int | None = Query(None, ge=1), user: Principal = Depends(optional_user)):
    with pg(user) as db:
        club_id = _club(db, user, club)
        rows = db.all("SELECT * FROM club_needs(%s)", (club_id,),
                      label="club_needs(): depth, age, contracts, injuries vs a league benchmark (window functions)")
    return ok(rows)


@router.get("/club/finances")
def club_finances(club: int | None = Query(None, ge=1), seasons: int = Query(10, ge=3, le=30),
                  user: Principal = Depends(optional_user)):
    """Transfer spending and income per season, with a running net (window function) and the
    all-time totals row that GROUPING SETS produced in the same pass over 838,737 transfers."""
    with pg(user) as db:
        club_id = _club(db, user, club)
        rows = db.all("""
            SELECT season_start, spent_eur, received_eur, net_eur, arrivals, departures,
                   sum(net_eur) OVER (ORDER BY season_start) AS cumulative_net_eur
            FROM mv_club_finances
            WHERE club_id = %s AND NOT is_total AND season_start <= extract(year FROM data_as_of())
            ORDER BY season_start DESC LIMIT %s""", (club_id, seasons),
                      label="spending per season (materialised view + running net window)")
        total = db.one("SELECT spent_eur, received_eur, net_eur, arrivals, departures FROM mv_club_finances "
                       "WHERE club_id = %s AND is_total", (club_id,), label="all-time totals (the GROUPING SETS row)")
    return ok({"seasons": rows[::-1], "total": total})


@router.get("/club/sell-candidates")
def sell_candidates(club: int | None = Query(None, ge=1), user: Principal = Depends(optional_user)):
    """Who to sell: players the market values above the AI range, ageing players whose value is
    falling, and expiring contracts that will leave for nothing unless sold now."""
    with pg(user) as db:
        club_id = _club(db, user, club)
        rows = db.all("""
            SELECT player_id, name, position, age, rating, market_value_eur, ai_value_eur, value_verdict,
                   contract_months, squad_role, eur_per_month, flags,
                   CASE WHEN value_verdict = 'overvalued' THEN 'Market pays more than the model thinks he is worth'
                        WHEN contract_months <= 12 AND market_value_eur >= 2000000
                             THEN 'Contract ends within a year - sell now or lose him for free'
                        WHEN age >= 30 AND eur_per_month < 0 THEN 'Ageing and his value is falling'
                        ELSE 'Barely used - frees a squad place and wages' END AS reason
            FROM club_squad(%s)
            WHERE loaned_out_to IS NULL
              AND ((value_verdict = 'overvalued' AND age >= 26)
                   OR (contract_months <= 12 AND market_value_eur >= 2000000)
                   OR (age >= 30 AND eur_per_month < 0)
                   OR (squad_role = 'fringe' AND age >= 23 AND market_value_eur >= 1000000))
            ORDER BY market_value_eur DESC""", (club_id,), label="sell candidates (filters over club_squad())")
    return ok(rows)


# ------------------------------------------------------------------ target finder
@router.get("/recruit/targets")
def targets(role: ROLES, club: int | None = Query(None, ge=1),
            max_fee: int | None = Query(None, ge=0), min_age: int | None = Query(None, ge=15, le=45),
            max_age: int | None = Query(None, ge=15, le=45), max_tier: int | None = Query(None, ge=1, le=5),
            league: str | None = Query(None, max_length=12), expiring: bool = False, undervalued: bool = False,
            w_quality: float = Query(30, ge=0, le=100), w_upgrade: float = Query(20, ge=0, le=100),
            w_value: float = Query(20, ge=0, le=100), w_youth: float = Query(10, ge=0, le=100),
            w_availability: float = Query(10, ge=0, le=100), w_contract: float = Query(10, ge=0, le=100),
            like: int | None = Query(None, description="rank by playing style too: a reference player id"),
            w_style: float = Query(20, ge=0, le=100), limit: int = Query(25, ge=5, le=100),
            user: Principal = Depends(optional_user)):
    if not any((w_quality, w_upgrade, w_value, w_youth, w_availability, w_contract)):
        raise HTTPException(400, "Give at least one criterion a weight above zero")
    with pg(user) as db:
        club_id = _club(db, user, club)
        rows = db.all("""SELECT * FROM recruitment_targets(
                             %s::int, %s::text, %s::bigint, %s::int, %s::int, %s::int, %s::text, %s, %s,
                             %s::numeric, %s::numeric, %s::numeric, %s::numeric, %s::numeric, %s::numeric, %s::int)""",
                      (club_id, role, max_fee, min_age, max_age, max_tier, league, expiring, undervalued,
                       w_quality, w_upgrade, w_value, w_youth, w_availability, w_contract,
                       limit * 3 if like else limit),
                      label="recruitment_targets(): six weighted, explainable components")
    style = None
    if like:
        style = _style_scores(like, [r["player_id"] for r in rows])
        total_w = w_quality + w_upgrade + w_value + w_youth + w_availability + w_contract
        for r in rows:
            sim = style["scores"].get(r["player_id"]) if style else None
            r["c_style"] = None if sim is None else round(max(0.0, sim), 3)
            # players without event data keep their score; a style match moves a player up
            if sim is not None and w_style:
                r["score"] = round((float(r["score"]) * total_w + w_style * 100 * max(0.0, sim)) / (total_w + w_style), 1)
        rows.sort(key=lambda r: (-(r["c_style"] is not None), -float(r["score"])))
        rows = rows[:limit]
    verdicts = _verdicts(user, [r["player_id"] for r in rows])
    for r in rows:
        r["report"] = verdicts.get(r["player_id"])
    return ok({"club_id": club_id, "role": role, "targets": rows, "style": style and {
        "reference": style["reference"], "covered": len(style["scores"]), "features": style["features"]}})


def _style_scores(ref_id: int, ids: list[int]) -> dict | None:
    """Cosine similarity of each candidate's per-90 playing-style vector to the reference
    player's, computed inside MongoDB ($zip + $reduce). Only players with enough StatsBomb
    minutes have a vector; best-effort if MongoDB is unavailable."""
    try:
        m = mongo()
        me = m.one("player_profiles", {"tm_id": ref_id, "vector": {"$exists": True}},
                   {"vector": 1, "name": 1, "vector_features": 1}, label="reference style vector")
        if not me:
            raise HTTPException(404, "The reference player has no event-data style profile (needs 270+ StatsBomb minutes)")
        sims = m.agg("player_profiles", P.cosine_similarity(
            me["vector"], {"tm_id": {"$in": ids}, "vector_features": me["vector_features"]}, limit=len(ids) or 1),
                     label="style similarity of candidates (cosine via $zip + $reduce)")
    except PyMongoError:
        return None
    return {"reference": {"player_id": ref_id, "name": me["name"]}, "features": me["vector_features"],
            "scores": {s["tm_id"]: s["similarity"] for s in sims}}


def _verdicts(user: Principal, ids: list[int]) -> dict:
    try:
        return latest_verdicts(user, ids) if user.user_id else {}
    except PyMongoError:
        return {}


# ------------------------------------------------------------------ shortlist (pipeline)
class TargetIn(BaseModel):
    player_id: int
    role_code: ROLES | None = None
    priority: int = Field(3, ge=1, le=5)
    max_fee_eur: int | None = Field(None, ge=0, le=2_000_000_000)
    notes: str | None = Field(None, max_length=1000)


class TargetPatch(BaseModel):
    version: int | None = None                    # optimistic check, when the client sends it
    status: STATUSES | None = None
    role_code: ROLES | None = None
    priority: int | None = Field(None, ge=1, le=5)
    max_fee_eur: int | None = Field(None, ge=0, le=2_000_000_000)
    notes: str | None = Field(None, max_length=1000)


SHORTLIST_SQL = """
    SELECT t.target_id, t.club_id, t.player_id, t.role_code, t.status, t.priority, t.max_fee_eur, t.notes,
           t.version, t.added_at, t.status_changed_at, u.display_name AS added_by,
           c.name, c.age, c.position, c.club_name, c.current_club_id, c.league_name, c.nationality, c.image_url,
           c.market_value_eur, c.rating, c.contract_expires,
           g.predicted_eur AS ai_value_eur, g.low_eur AS ai_low_eur, g.high_eur AS ai_high_eur, g.verdict AS value_verdict,
           m.eur_per_month,
           (SELECT v.value_eur FROM market_valuations v WHERE v.player_id = t.player_id
              AND v.valuation_date <= t.added_at::date ORDER BY v.valuation_date DESC LIMIT 1) AS value_when_added,
           coalesce(ip.currently_injured, false) AS currently_injured, coalesce(ip.days_missed_3y, 0) AS days_missed_3y,
           (SELECT count(*) FROM target_events e WHERE e.target_id = t.target_id)::int AS moves
    FROM targets t
    JOIN v_player_card c ON c.player_id = t.player_id
    JOIN app_users u ON u.user_id = t.added_by
    LEFT JOIN v_value_gap g ON g.player_id = t.player_id
    LEFT JOIN mv_value_momentum m ON m.player_id = t.player_id
    LEFT JOIN v_injury_profile ip ON ip.player_id = t.player_id
    """


@router.get("/shortlist")
def shortlist(user: Principal = Depends(current_user)):
    with pg(user) as db:
        rows = db.all(SHORTLIST_SQL + " ORDER BY t.priority, t.status_changed_at DESC",
                      label="the club's shortlist (RLS: own rows + the club's shared rows - no WHERE needed)")
        moves = db.all("SELECT * FROM pipeline_transitions ORDER BY from_status, to_status",
                       label="legal pipeline moves (state machine)")
    verdicts = _verdicts(user, [r["player_id"] for r in rows])
    for r in rows:
        r["report"] = verdicts.get(r["player_id"])
    return ok({"targets": rows, "transitions": moves})


@router.post("/shortlist", status_code=201)
def add_target(body: TargetIn, user: Principal = Depends(current_user)):
    with pg(user) as db:
        club = db.val("SELECT app_home_club()", label="the user's club")
        if club is None:
            raise HTTPException(409, "Your account is not attached to a club.")
        tid = db.val("""INSERT INTO targets (club_id, player_id, added_by, role_code, priority, max_fee_eur, notes)
                        VALUES (%s, %s, app_user_id(), %s, %s, %s, %s)
                        ON CONFLICT (club_id, player_id) DO NOTHING RETURNING target_id""",
                     (club, body.player_id, body.role_code, body.priority, body.max_fee_eur, body.notes),
                     label="add target (trigger: not already ours, available; RLS: own club)")
        if tid is None:
            raise HTTPException(409, "This player is already on the club's shortlist.")
        row = db.one(SHORTLIST_SQL + " WHERE t.target_id = %s", (tid,), label="new target")
        activity.queue(db, user, "target-added", audience="club", club_id=club, player=row["name"],
                       player_id=body.player_id)
    sync.kick()
    return ok(row)


@router.patch("/shortlist/{target_id}")
def update_target(target_id: int, body: TargetPatch, user: Principal = Depends(current_user)):
    fields = {k: v for k, v in body.model_dump(exclude={"version"}, exclude_unset=True).items()}
    if not fields:
        raise HTTPException(400, "Nothing to update")
    with pg(user) as db:
        before = db.one("SELECT status, club_id FROM targets WHERE target_id = %s", (target_id,), label="target")
        if not before:
            raise HTTPException(404, "Target not found")
        sets = ", ".join(f"{k} = %({k})s" for k in fields)              # keys come from the model
        cond = " AND version = %(v)s" if body.version is not None else ""
        n = db.exec(f"UPDATE targets SET {sets} WHERE target_id = %(id)s{cond}",
                    {**fields, "id": target_id, "v": body.version},
                    label="update target (trigger: legal pipeline move? role allowed? history row)")
        if n == 0:
            raise HTTPException(409, "This target was changed elsewhere - reload and try again")
        row = db.one(SHORTLIST_SQL + " WHERE t.target_id = %s", (target_id,), label="updated target")
        if "status" in fields and fields["status"] != before["status"]:
            activity.queue(db, user, "target-moved", audience="club", club_id=before["club_id"],
                           player=row["name"], player_id=row["player_id"], **{"from": before["status"],
                                                                              "to": fields["status"]})
    sync.kick()
    return ok(row)


@router.delete("/shortlist/{target_id}")
def remove_target(target_id: int, user: Principal = Depends(current_user)):
    with pg(user) as db:
        n = db.exec("DELETE FROM targets WHERE target_id = %s", (target_id,),
                    label="remove target (RLS: whoever added it, or the club's manager)")
    if not n:
        raise HTTPException(404, "Target not found, or only the club's manager may remove it")
    return ok({"deleted": target_id})


@router.get("/shortlist/{target_id}/history")
def target_history(target_id: int, user: Principal = Depends(current_user)):
    with pg(user) as db:
        rows = db.all("""SELECT e.event_id, e.from_status, e.to_status, e.changed_at, u.display_name AS changed_by
                         FROM target_events e LEFT JOIN app_users u ON u.user_id = e.changed_by
                         WHERE e.target_id = %s ORDER BY e.changed_at, e.event_id""", (target_id,),
                      label="pipeline history (append-only, written by trigger)")
    return ok(rows)
