"""Squad builder. Business rules live in the database (triggers + RLS); the API
only orchestrates calls and translates rule violations into friendly messages."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from pymongo.errors import PyMongoError

from app import activity, idempotency, sync
from app.db import Principal, mongo, pg
from app.responses import ok
from app.security import current_user, optional_user

router = APIRouter(prefix="/api", tags=["squads"])


class SquadIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    formation_id: int = Field(ge=1, le=20)
    budget_eur: int = Field(ge=1_000_000, le=3_000_000_000)
    max_per_club: int = Field(3, ge=1, le=11)
    is_public: bool = False
    notes: str | None = Field(None, max_length=1000)


class SquadPatch(BaseModel):
    version: int
    name: str | None = Field(None, min_length=1, max_length=60)
    budget_eur: int | None = Field(None, ge=1_000_000, le=3_000_000_000)
    max_per_club: int | None = Field(None, ge=1, le=11)
    is_public: bool | None = None
    notes: str | None = Field(None, max_length=1000)
    formation_id: int | None = Field(None, ge=1, le=20)


class SlotIn(BaseModel):
    player_id: int


class AutoFill(BaseModel):
    include_bench: bool = False
    max_age: int | None = Field(None, ge=16, le=40)


@router.get("/formations")
def formations():
    with pg() as db:
        forms = db.all("SELECT * FROM formations ORDER BY formation_id", label="formations")
        slots = db.all("""SELECT fs.*, sr.label AS role_label FROM formation_slots fs
                          JOIN slot_roles sr USING (role_code) ORDER BY formation_id, sort_order""",
                       label="formation slots (weak entity)")
        links = db.all("SELECT * FROM formation_links ORDER BY formation_id", label="chemistry links")
    for f in forms:
        f["slots"] = [s for s in slots if s["formation_id"] == f["formation_id"]]
        f["links"] = [link for link in links if link["formation_id"] == f["formation_id"]]
    return ok(forms)


@router.get("/squads")
def list_squads(user: Principal = Depends(optional_user)):
    with pg(user) as db:
        rows = db.all("""SELECT * FROM v_squad_overview
                         ORDER BY (owner_id = app_user_id()) DESC NULLS LAST, updated_at DESC""",
                      label="squads visible to this user (row-level security via security_invoker view)")
    return ok(rows)


@router.post("/squads", status_code=201)
def create_squad(body: SquadIn, user: Principal = Depends(current_user),
                 key: str | None = Depends(idempotency.header)):
    with pg(user) as db:
        replay = idempotency.claim(db, key, "POST /api/squads", body.model_dump())
        if replay is not None:
            return ok(replay)
        sid = db.val("""INSERT INTO squads (owner_id, name, formation_id, budget_eur, max_per_club, is_public, notes)
                        VALUES (app_user_id(), %s, %s, %s, %s, %s, %s) RETURNING squad_id""",
                     (body.name.strip(), body.formation_id, body.budget_eur, body.max_per_club, body.is_public,
                      body.notes), label="create squad (RLS WITH CHECK owner = current user)")
        activity.queue(db, user, "squad-created", public=body.is_public, squad_id=sid, name=body.name)
        out = {"squad_id": sid}
        idempotency.store(db, key, out)
    sync.kick()
    return ok(out)


def _squad_detail(db, squad_id: int) -> dict:
    overview = db.one("SELECT * FROM v_squad_overview WHERE squad_id = %s", (squad_id,), label="squad overview")
    if not overview:
        raise HTTPException(404, "Squad not found (or not visible to you)")
    slots = db.all("""
        SELECT fs.slot_code, fs.role_code, sr.label AS role_label, fs.x, fs.y, fs.is_starter, fs.sort_order,
               sp.player_id, sp.is_captain, sp.cost_eur, c.name, c.position, c.position_group, c.age, c.market_value_eur,
               c.rating, c.club_name, c.current_club_id, c.league_id, c.league_name, c.nationality, c.image_url,
               player_fit(fs.role_code, sp.player_id) AS fit,
               ip.days_missed_3y, ip.currently_injured, l.sb_player_id
        FROM squads s
        JOIN formation_slots fs ON fs.formation_id = s.formation_id
        JOIN slot_roles sr ON sr.role_code = fs.role_code
        LEFT JOIN squad_players sp ON sp.squad_id = s.squad_id AND sp.slot_code = fs.slot_code
        LEFT JOIN v_player_card c ON c.player_id = sp.player_id
        -- LATERAL + OFFSET 0: aggregate the injuries of these 18 players only (index scan per slot),
        -- instead of grouping all 143k injuries and hash-joining (118 ms -> 2 ms)
        LEFT JOIN LATERAL (SELECT * FROM v_injury_profile v WHERE v.player_id = sp.player_id OFFSET 0) ip ON TRUE
        LEFT JOIN sb_player_links l ON l.player_id = sp.player_id
        WHERE s.squad_id = %s ORDER BY fs.sort_order""", (squad_id,), label="slots + players (outer joins)")
    chem = {r["slot_code"]: r for r in db.all("SELECT * FROM squad_chemistry(%s)", (squad_id,),
                                                label="chemistry per player (SQL function)")}
    links = db.all("SELECT * FROM squad_links(%s)", (squad_id,), label="chemistry links (LATERAL)")
    mix = db.all("""
        SELECT 'nationality' AS kind, co.name AS label, count(*) AS n
        FROM squad_players sp JOIN player_citizenships pc ON pc.player_id = sp.player_id AND pc.is_primary
        JOIN countries co USING (country_id) WHERE sp.squad_id = %(s)s GROUP BY co.name
        UNION ALL
        SELECT 'league', coalesce(l.name, 'Other'), count(*)
        FROM squad_players sp JOIN players p USING (player_id) LEFT JOIN clubs c ON c.club_id = p.current_club_id
        LEFT JOIN competitions l ON l.competition_id = c.league_id WHERE sp.squad_id = %(s)s GROUP BY l.name
        ORDER BY 1, 3 DESC""", {"s": squad_id}, label="squad mix by nationality / league")
    for s in slots:
        c = chem.get(s["slot_code"])
        s["chemistry"] = c["chemistry"] if c else None
        s["link_avg"] = float(c["link_avg"]) if c else None
    starters = [s for s in slots if s["is_starter"] and s["player_id"]]
    team_chem = round(100 * sum((s["chemistry"] or 0) for s in starters) / 110) if starters else 0
    overview["team_chemistry"] = team_chem
    overview["injury_days_3y"] = sum(s["days_missed_3y"] or 0 for s in starters)
    violations = db.all("SELECT * FROM squad_violations(%s)", (squad_id,),
                        label="rules the lineup breaks now (after transfers or position changes)")
    return {"squad": overview, "slots": slots, "links": links, "mix": mix, "violations": violations}


def _with_event_output(detail: dict) -> dict:
    """Cross-database enrichment: event-data output of the starting XI (MongoDB). Best-effort -
    the squad is complete without it, so a MongoDB outage must not fail a squad request."""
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


@router.get("/squads/{squad_id}")
def get_squad(squad_id: int, user: Principal = Depends(optional_user)):
    with pg(user) as db:
        detail = _squad_detail(db, squad_id)
    return ok(_with_event_output(detail))


@router.patch("/squads/{squad_id}")
def update_squad(squad_id: int, body: SquadPatch, user: Principal = Depends(current_user)):
    fields = {k: v for k, v in body.model_dump(exclude={"version", "formation_id"}).items() if v is not None}
    with pg(user) as db:
        # optimistic concurrency: only succeeds if nobody changed the squad since the client loaded it
        sets = ", ".join(f"{k} = %({k})s" for k in fields)            # keys are whitelisted model fields
        row = db.one(f"""UPDATE squads SET {sets + ', ' if sets else ''}version = version + 1
                         WHERE squad_id = %(id)s AND version = %(version)s RETURNING is_public""",
                     {**fields, "id": squad_id, "version": body.version},
                     label="update with optimistic version check")
        if row is None:
            exists = db.val("SELECT 1 FROM squads WHERE squad_id = %s", (squad_id,), label="exists?")
            raise HTTPException(409 if exists else 404,
                                "This squad was changed elsewhere - reload and try again" if exists
                                else "Squad not found")
        released = None
        if body.formation_id:
            released = db.val("SELECT change_squad_formation(%s, %s::smallint)", (squad_id, body.formation_id),
                              label="change formation (DEFERRABLE constraints, checked at COMMIT)")
        activity.queue(db, user, "squad-updated", public=row["is_public"], squad_id=squad_id,
                       fields=list(fields) + (["formation"] if body.formation_id else []))
        detail = _squad_detail(db, squad_id)
    sync.kick()
    detail["released"] = released
    return ok(_with_event_output(detail))


@router.delete("/squads/{squad_id}")
def delete_squad(squad_id: int, user: Principal = Depends(current_user)):
    with pg(user) as db:
        row = db.one("DELETE FROM squads WHERE squad_id = %s RETURNING is_public", (squad_id,),
                     label="delete squad (RLS: owner/admin only; players cascade)")
        if row is None:
            raise HTTPException(404, "Squad not found or not yours")
        activity.queue(db, user, "squad-deleted", public=row["is_public"], squad_id=squad_id)
    sync.kick()
    return ok({"deleted": squad_id})


@router.put("/squads/{squad_id}/slots/{slot}")
def set_slot(squad_id: int, slot: str, body: SlotIn, user: Principal = Depends(current_user)):
    with pg(user) as db:
        n = db.exec("""
            INSERT INTO squad_players (squad_id, formation_id, slot_code, player_id)
            SELECT squad_id, formation_id, %(slot)s, %(player)s FROM squads WHERE squad_id = %(squad)s
            ON CONFLICT (squad_id, slot_code) DO UPDATE SET player_id = EXCLUDED.player_id, is_captain = FALSE,
                                                         added_at = now()""",
                    {"slot": slot, "player": body.player_id, "squad": squad_id},
                    label="upsert slot (BEFORE trigger enforces position, club limit, budget)")
        if n == 0:
            raise HTTPException(404, "Squad not found or not yours")
        row = db.one("""SELECT s.is_public, (SELECT name FROM players WHERE player_id = %s) AS player
                        FROM squads s WHERE s.squad_id = %s""", (body.player_id, squad_id), label="player name")
        activity.queue(db, user, "player-signed", public=row["is_public"], squad_id=squad_id, slot=slot,
                       player=row["player"])
        detail = _squad_detail(db, squad_id)
    sync.kick()
    return ok(_with_event_output(detail))


@router.delete("/squads/{squad_id}/slots/{slot}")
def clear_slot(squad_id: int, slot: str, user: Principal = Depends(current_user)):
    with pg(user) as db:
        db.exec("DELETE FROM squad_players WHERE squad_id = %s AND slot_code = %s", (squad_id, slot),
                label="remove player from slot")
        detail = _squad_detail(db, squad_id)
    return ok(_with_event_output(detail))


@router.post("/squads/{squad_id}/captain/{slot}")
def set_captain(squad_id: int, slot: str, user: Principal = Depends(current_user)):
    with pg(user) as db:
        db.exec("UPDATE squad_players SET is_captain = FALSE WHERE squad_id = %s AND is_captain",
                (squad_id,), label="clear captain")
        n = db.exec("UPDATE squad_players SET is_captain = TRUE WHERE squad_id = %s AND slot_code = %s",
                    (squad_id, slot), label="set captain (partial unique index: one per squad)")
        if n == 0:
            raise HTTPException(404, "No player in that slot")
        detail = _squad_detail(db, squad_id)
    return ok(_with_event_output(detail))


@router.post("/squads/{squad_id}/autofill")
def autofill(squad_id: int, body: AutoFill, user: Principal = Depends(current_user)):
    with pg(user) as db:
        n = db.val("SELECT auto_fill_squad(%s, %s, %s)", (squad_id, body.include_bench, body.max_age),
                   label="auto_fill_squad(): fair-share greedy in PL/pgSQL")
        detail = _squad_detail(db, squad_id)
        activity.queue(db, user, "squad-autofilled", public=detail["squad"]["is_public"], squad_id=squad_id,
                       added=n)
    sync.kick()
    detail["added"] = n
    return ok(_with_event_output(detail))


@router.post("/squads/{squad_id}/clear")
def clear_squad(squad_id: int, user: Principal = Depends(current_user)):
    with pg(user) as db:
        db.exec("DELETE FROM squad_players WHERE squad_id = %s", (squad_id,), label="clear lineup")
        detail = _squad_detail(db, squad_id)
    return ok(_with_event_output(detail))


@router.get("/squads/{squad_id}/suggest")
def suggest(squad_id: int, slot: str = Query(max_length=8), q: str | None = Query(None, max_length=60),
            max_age: int | None = Query(None, ge=16, le=45), max_value: int | None = Query(None, ge=0),
            limit: int = Query(15, ge=1, le=50), user: Principal = Depends(optional_user)):
    with pg(user) as db:
        rows = db.all("SELECT * FROM suggest_for_slot(%s, %s, %s, %s, %s, %s)",
                      (squad_id, slot, limit, q, max_age, max_value),
                      label="suggest_for_slot(): LATERAL top-N per eligible position")
    return ok(rows)
