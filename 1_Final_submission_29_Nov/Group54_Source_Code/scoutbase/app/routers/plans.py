"""Transfer plans: next season's squad as the manager wants it - current players and signings
in a formation, the players who leave, and a budget that counts the money raised by sales.

Business rules live in the database (triggers in sql/09_recruitment.sql, row-level security in
sql/11_security.sql); the API orchestrates multi-statement changes inside one transaction and
translates rule violations (SQLSTATE SB0xx) into friendly messages.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from app import activity, idempotency, sync
from app.db import Principal, mongo, pg
from app.responses import ok
from app.security import current_user, optional_user

router = APIRouter(prefix="/api", tags=["plans"])


class PlanIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    formation_id: int = Field(ge=1, le=20)
    budget_eur: int = Field(ge=0, le=2_000_000_000)
    is_shared: bool = True
    notes: str | None = Field(None, max_length=1000)
    start_from_squad: bool = True          # place the club's current players first


class PlanPatch(BaseModel):
    version: int
    name: str | None = Field(None, min_length=1, max_length=60)
    budget_eur: int | None = Field(None, ge=0, le=2_000_000_000)
    is_shared: bool | None = None
    notes: str | None = Field(None, max_length=1000)
    formation_id: int | None = Field(None, ge=1, le=20)


class SlotIn(BaseModel):
    player_id: int
    fee_eur: int | None = Field(None, ge=0, le=2_000_000_000)    # an explicit bid for a signing


class DepartureIn(BaseModel):
    player_id: int
    kind: Literal["sell", "loan", "release"] = "sell"
    fee_eur: int | None = Field(None, ge=0, le=2_000_000_000)    # default: market value for a sale


class AutoPick(BaseModel):
    include_bench: bool = True


@router.get("/formations")
def formations():
    with pg() as db:
        forms = db.all("SELECT * FROM formations ORDER BY formation_id", label="formations")
        slots = db.all("""SELECT fs.*, sr.label AS role_label FROM formation_slots fs
                          JOIN slot_roles sr USING (role_code) ORDER BY formation_id, sort_order""",
                       label="formation slots (weak entity)")
    for f in forms:
        f["slots"] = [s for s in slots if s["formation_id"] == f["formation_id"]]
    return ok(forms)


@router.get("/plans")
def list_plans(user: Principal = Depends(optional_user)):
    with pg(user) as db:
        rows = db.all("SELECT * FROM v_plan_overview ORDER BY updated_at DESC",
                      label="plans visible to this user (row-level security via a security_invoker view)")
    return ok(rows)


def _club_of(db, user: Principal) -> int:
    club = db.val("SELECT app_home_club()", label="the user's club")
    if club is None:
        raise HTTPException(409, "Your account is not attached to a club, so there is nothing to plan for.")
    return club


@router.post("/plans", status_code=201)
def create_plan(body: PlanIn, user: Principal = Depends(current_user),
                key: str | None = Depends(idempotency.header)):
    if user.role not in ("manager", "admin"):
        raise HTTPException(403, "Only a manager holds transfer plans (they carry the transfer budget).")
    with pg(user) as db:
        replay = idempotency.claim(db, key, "POST /api/plans", body.model_dump())
        if replay is not None:
            return ok(replay)
        club = _club_of(db, user)
        pid = db.val("""INSERT INTO transfer_plans (owner_id, club_id, name, formation_id, budget_eur, is_shared, notes)
                        VALUES (app_user_id(), %s, %s, %s, %s, %s, %s) RETURNING plan_id""",
                     (club, body.name, body.formation_id, body.budget_eur, body.is_shared, body.notes),
                     label="create plan (RLS WITH CHECK: own club, manager role)")
        placed = 0
        if body.start_from_squad:
            placed = db.val("SELECT autopick_plan(%s, true)", (pid,),
                            label="autopick_plan(): seat the current squad by fit and rating (PL/pgSQL)")
        response = {"plan_id": pid, "placed": placed}
        idempotency.store(db, key, response)
        activity.queue(db, user, "plan-created", audience="club" if body.is_shared else "private",
                       club_id=club, plan_id=pid, name=body.name)
    sync.kick()
    return ok(response)


SLOTS_SQL = """
    SELECT fs.slot_code, fs.role_code, sr.label AS role_label, fs.x, fs.y, fs.is_starter, fs.sort_order,
           ps.player_id, ps.source, ps.fee_eur, p.name, coalesce(p.position, p.position_group::text) AS position,
           age_at(p.date_of_birth) AS age, p.market_value_eur, p.contract_expires, p.image_url,
           c.name AS club_name, r.rating, player_fit(fs.role_code, ps.player_id) AS fit,
           g.predicted_eur AS ai_value_eur, g.verdict AS value_verdict,
           coalesce(ip.currently_injured, false) AS currently_injured, coalesce(ip.days_missed_3y, 0) AS days_missed_3y
    FROM transfer_plans tp
    JOIN formation_slots fs  ON fs.formation_id = tp.formation_id
    JOIN slot_roles sr       ON sr.role_code = fs.role_code
    LEFT JOIN plan_slots ps  ON ps.plan_id = tp.plan_id AND ps.slot_code = fs.slot_code
    LEFT JOIN players p      ON p.player_id = ps.player_id
    LEFT JOIN clubs c        ON c.club_id = p.current_club_id
    LEFT JOIN mv_player_ratings r ON r.player_id = ps.player_id
    LEFT JOIN v_value_gap g  ON g.player_id = ps.player_id
    LEFT JOIN v_injury_profile ip ON ip.player_id = ps.player_id
    WHERE tp.plan_id = %s ORDER BY fs.sort_order"""

# needs before and after the plan: the best natural option per role in the club today vs in
# the plan's lineup - does the plan actually fix the weaknesses the audit found?
IMPACT_SQL = """
    WITH needs AS (SELECT * FROM club_needs(%(club)s)),
    planned AS (
        SELECT pf.role_code, max(r.rating) AS best, count(*) AS depth,
               bool_or(ps.source = 'signing') AS via_signing
        FROM plan_slots ps
        JOIN mv_player_ratings r ON r.player_id = ps.player_id
        JOIN position_fit pf ON pf.position = r.pos_key AND pf.fit >= 85
        WHERE ps.plan_id = %(plan)s
        GROUP BY pf.role_code
    ),
    leaving AS (
        SELECT pf.role_code, count(*) AS n
        FROM plan_departures d
        JOIN mv_player_ratings r ON r.player_id = d.player_id
        JOIN position_fit pf ON pf.position = r.pos_key AND pf.fit >= 85
        WHERE d.plan_id = %(plan)s GROUP BY pf.role_code
    )
    SELECT n.role_code, n.label, n.need_score, n.benchmark, n.best_rating AS before_best, n.depth AS before_depth,
           pl.best AS after_best, coalesce(pl.depth, 0) AS after_depth_in_plan, coalesce(pl.via_signing, false) AS via_signing,
           coalesce(lv.n, 0) AS leaving
    FROM needs n
    LEFT JOIN planned pl ON pl.role_code = n.role_code
    LEFT JOIN leaving lv ON lv.role_code = n.role_code
    ORDER BY n.need_score DESC"""


def _detail(db, plan_id: int) -> dict:
    overview = db.one("SELECT * FROM v_plan_overview WHERE plan_id = %s", (plan_id,), label="plan overview (view)")
    if not overview:
        raise HTTPException(404, "Plan not found")
    slots = db.all(SLOTS_SQL, (plan_id,), label="slots + players + AI value (outer joins)")
    departures = db.all("""
        SELECT d.player_id, d.kind, d.fee_eur, p.name, coalesce(p.position, p.position_group::text) AS position,
               age_at(p.date_of_birth) AS age, p.market_value_eur, g.predicted_eur AS ai_value_eur, g.verdict AS value_verdict
        FROM plan_departures d JOIN players p USING (player_id)
        LEFT JOIN v_value_gap g USING (player_id)
        WHERE d.plan_id = %s ORDER BY d.fee_eur DESC""", (plan_id,), label="departures")
    others = db.all("""
        SELECT s.player_id, s.name, s.position, s.position_group, s.age, s.rating, s.market_value_eur,
               s.ai_value_eur, s.value_verdict, s.contract_months, s.squad_role, s.flags, s.loaned_out_to
        FROM club_squad(%(club)s) s
        WHERE NOT EXISTS (SELECT 1 FROM plan_slots ps WHERE ps.plan_id = %(plan)s AND ps.player_id = s.player_id)
          AND NOT EXISTS (SELECT 1 FROM plan_departures d WHERE d.plan_id = %(plan)s AND d.player_id = s.player_id)
        ORDER BY s.position_group, s.rating DESC NULLS LAST""", {"club": overview["club_id"], "plan": plan_id},
                    label="rest of the squad: club_squad() minus planned and leaving players")
    violations = db.all("SELECT * FROM plan_violations(%s)", (plan_id,),
                        label="what the plan gets wrong now (players moved on since)")
    impact = db.all(IMPACT_SQL, {"club": overview["club_id"], "plan": plan_id},
                    label="needs before vs after the plan (club_needs() + plan lineup)")
    return {"plan": overview, "slots": slots, "departures": departures, "unassigned": others,
            "violations": violations, "impact": impact}


def _with_event_output(detail: dict) -> dict:
    """Cross-database enrichment: event-data output of the planned starting XI (MongoDB).
    Best-effort - the plan is complete without it, so a MongoDB outage must not fail it."""
    tm_ids = [s["player_id"] for s in detail["slots"] if s["is_starter"] and s["player_id"]]
    try:
        profiles = mongo().find("player_profiles", {"tm_id": {"$in": tm_ids}, "minutes": {"$gte": 180}},
                                {"tm_id": 1, "per90": 1, "minutes": 1}, label="XI event profiles (cross-DB)")
    except PyMongoError:
        detail["event_output"] = None
        return detail
    keys = ["np_xg", "xa", "shots", "key_passes", "progressive_passes", "progressive_carries", "pressures",
            "tackles_won", "interceptions"]
    detail["event_output"] = {"covered": len(profiles), "of": len(tm_ids),
                              "per90": {k: round(sum(p["per90"].get(k, 0) for p in profiles), 2) for k in keys}}
    return detail


@router.get("/plans/{plan_id}")
def get_plan(plan_id: int, user: Principal = Depends(optional_user)):
    with pg(user) as db:
        detail = _detail(db, plan_id)
    return ok(_with_event_output(detail))


@router.patch("/plans/{plan_id}")
def update_plan(plan_id: int, body: PlanPatch, user: Principal = Depends(current_user)):
    fields = {k: v for k, v in body.model_dump(exclude={"version", "formation_id"}).items() if v is not None}
    with pg(user) as db:
        if fields:
            sets = ", ".join(f"{k} = %({k})s" for k in fields)     # keys come from the model, not the client
            n = db.exec(f"UPDATE transfer_plans SET {sets}, version = version + 1 WHERE plan_id = %(id)s AND version = %(v)s",
                        {**fields, "id": plan_id, "v": body.version}, label="update with optimistic version check")
            if n == 0:
                exists = db.val("SELECT 1 FROM transfer_plans WHERE plan_id = %s", (plan_id,), label="exists?")
                raise HTTPException(409 if exists else 404,
                                    "This plan was changed elsewhere - reload and try again" if exists
                                    else "Plan not found")
        released = None
        if body.formation_id is not None:
            released = db.val("SELECT change_plan_formation(%s, %s::smallint)", (plan_id, body.formation_id),
                              label="change formation (DEFERRABLE constraints, checked at COMMIT)")
        detail = _detail(db, plan_id)
    detail["released"] = released
    return ok(_with_event_output(detail))


@router.delete("/plans/{plan_id}")
def delete_plan(plan_id: int, user: Principal = Depends(current_user)):
    with pg(user) as db:
        n = db.exec("DELETE FROM transfer_plans WHERE plan_id = %s", (plan_id,),
                    label="delete plan (RLS: owner/admin only; lineup and departures cascade)")
    if not n:
        raise HTTPException(404, "Plan not found or not yours")
    return ok({"deleted": plan_id})


def _formation(db, plan_id: int) -> int:
    f = db.val("SELECT formation_id FROM transfer_plans WHERE plan_id = %s", (plan_id,), label="plan formation")
    if f is None:
        raise HTTPException(404, "Plan not found")
    return f


@router.put("/plans/{plan_id}/slots/{slot}")
def set_slot(plan_id: int, slot: str, body: SlotIn, user: Principal = Depends(current_user)):
    """Place a player in a slot. If he is already elsewhere in the plan he MOVES (same row, so
    a signing keeps the fee agreed for him); otherwise he is added, and the BEFORE trigger
    decides whether he is a squad player or a signing and checks fit and budget."""
    slot = slot.upper()
    with pg(user) as db:
        formation = _formation(db, plan_id)
        db.exec("DELETE FROM plan_slots WHERE plan_id = %s AND slot_code = %s AND player_id <> %s",
                (plan_id, slot, body.player_id), label="free the target slot")
        moved = db.exec("UPDATE plan_slots SET slot_code = %s WHERE plan_id = %s AND player_id = %s",
                        (slot, plan_id, body.player_id), label="move the player within the plan (fit re-checked)")
        if not moved:
            db.exec("""INSERT INTO plan_slots (plan_id, formation_id, slot_code, player_id, fee_eur)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (plan_id, formation, slot, body.player_id, body.fee_eur or 0),
                    label="place player (BEFORE trigger: fit, availability, squad/signing, budget net of sales)")
        detail = _detail(db, plan_id)
    return ok(_with_event_output(detail))


@router.delete("/plans/{plan_id}/slots/{slot}")
def clear_slot(plan_id: int, slot: str, user: Principal = Depends(current_user)):
    with pg(user) as db:
        db.exec("DELETE FROM plan_slots WHERE plan_id = %s AND slot_code = %s", (plan_id, slot.upper()),
                label="take player out of the slot")
        detail = _detail(db, plan_id)
    return ok(_with_event_output(detail))


@router.post("/plans/{plan_id}/departures")
def add_departure(plan_id: int, body: DepartureIn, user: Principal = Depends(current_user)):
    """Mark one of the club's players as leaving. In one transaction: take him out of the
    lineup, then record the departure (the trigger checks he is the club's player); the sale
    fee defaults to his market value and becomes money the plan can spend."""
    with pg(user) as db:
        _formation(db, plan_id)
        db.exec("DELETE FROM plan_slots WHERE plan_id = %s AND player_id = %s", (plan_id, body.player_id),
                label="take him out of the lineup first")
        fee = body.fee_eur
        if fee is None:
            fee = 0 if body.kind != "sell" else (db.val(
                "SELECT market_value_eur FROM players WHERE player_id = %s", (body.player_id,),
                label="default sale fee = market value") or 0)
        db.exec("""INSERT INTO plan_departures (plan_id, player_id, kind, fee_eur) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (plan_id, player_id) DO UPDATE SET kind = EXCLUDED.kind, fee_eur = EXCLUDED.fee_eur""",
                (plan_id, body.player_id, body.kind, fee),
                label="record departure (trigger: must be the club's player; budget re-checked on a lower fee)")
        detail = _detail(db, plan_id)
    return ok(_with_event_output(detail))


@router.delete("/plans/{plan_id}/departures/{player_id}")
def cancel_departure(plan_id: int, player_id: int, user: Principal = Depends(current_user)):
    with pg(user) as db:
        n = db.exec("DELETE FROM plan_departures WHERE plan_id = %s AND player_id = %s", (plan_id, player_id),
                    label="cancel departure (AFTER trigger: refused if the signings need that money)")
        if not n:
            raise HTTPException(404, "No such departure in this plan")
        detail = _detail(db, plan_id)
    return ok(_with_event_output(detail))


@router.post("/plans/{plan_id}/autopick")
def autopick(plan_id: int, body: AutoPick, user: Principal = Depends(current_user)):
    with pg(user) as db:
        n = db.val("SELECT autopick_plan(%s, %s)", (plan_id, body.include_bench),
                   label="autopick_plan(): greedy seating of the current squad in PL/pgSQL")
        detail = _detail(db, plan_id)
    detail["placed"] = n
    return ok(_with_event_output(detail))


@router.post("/plans/{plan_id}/clear")
def clear_plan(plan_id: int, user: Principal = Depends(current_user)):
    with pg(user) as db:
        db.exec("DELETE FROM plan_slots WHERE plan_id = %s", (plan_id,), label="clear lineup")
        detail = _detail(db, plan_id)
    return ok(_with_event_output(detail))


@router.get("/plans/{plan_id}/suggest")
def suggest(plan_id: int, slot: str = Query(max_length=8), q: str | None = Query(None, max_length=60),
            max_age: int | None = Query(None, ge=16, le=45), max_fee: int | None = Query(None, ge=0),
            limit: int = Query(8, ge=1, le=30), user: Principal = Depends(optional_user)):
    with pg(user) as db:
        rows = db.all("SELECT * FROM suggest_for_plan_slot(%s, %s, %s, %s, %s, %s)",
                      (plan_id, slot.upper(), limit, q, max_age, max_fee),
                      label="suggest_for_plan_slot(): own squad, shortlist and market (LATERAL top-N)")
    return ok(rows)
