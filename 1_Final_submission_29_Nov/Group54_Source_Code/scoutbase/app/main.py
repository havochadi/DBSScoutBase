"""Scoutbase API - FastAPI application entry point.

    uvicorn app.main:app --reload            (development)
    python -m app                            (convenience launcher)
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import errors as pg_errors
from pymongo import errors as mongo_errors

from app import db, sync, trace
from app.config import ROOT
from app.routers import admin, ai, auth, bench, insights, meta, plans, players, recruitment, scouting

# friendly messages for well-known constraints (the constraint name comes from PostgreSQL)
CONSTRAINT_MESSAGES = {
    "transfer_plans_owner_id_name_key": "You already have a plan with that name.",
    "plan_slots_plan_id_player_id_key": "That player is already in this plan.",
    "plan_slots_pkey": "That slot is already taken.",
    "targets_club_id_player_id_key": "This player is already on the club's shortlist.",
    "targets_fee_before_negotiation": "Set the maximum fee the club will pay before opening negotiations.",
    "targets_priority_check": "Priority must be between 1 and 5.",
    "plan_departures_check": "Releasing a player brings in no fee.",
    "app_users_username_key": "That username is taken.",
    "app_users_username_check": "Usernames are 3-30 letters, digits, '_' or '.'.",
    "transfers_check": "A transfer must be between two different clubs.",
    "ex_no_overlapping_spells": "That would place the player at two clubs at the same time.",
    "transfer_plans_budget_eur_check": "The transfer budget must be at most EUR 2bn.",
}


def _json(status: int, body: dict) -> JSONResponse:
    return JSONResponse(status_code=status, content=body)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init()
    sync.start()
    yield
    sync.stop()
    db.close()


app = FastAPI(title="Scoutbase API", version="1.0.0", lifespan=lifespan,
              description="INF2003 Group 54 - recruitment intelligence for football managers (PostgreSQL + MongoDB)")


@app.middleware("http")
async def start_trace(request: Request, call_next):
    trace.start()
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@app.exception_handler(pg_errors.Error)
async def postgres_error(_: Request, exc: pg_errors.Error):
    state = exc.sqlstate or ""
    diag = exc.diag
    constraint = diag.constraint_name
    message = diag.message_primary or str(exc)
    if state.startswith("SB"):                       # custom business-rule violations from triggers
        return _json(409, {"error": message, "code": state, "hint": diag.message_hint})
    if state in ("23505", "23P01"):                   # unique / exclusion violation
        return _json(409, {"error": CONSTRAINT_MESSAGES.get(constraint, message), "code": state,
                                  "constraint": constraint})
    if state == "23503":
        if message.startswith("insert or update"):       # child row points at a parent that does not exist
            return _json(409, {"error": f"Referenced record does not exist (foreign key {constraint}).",
                               "code": state, "constraint": constraint})
        return _json(409, {"error": "This row is referenced by other data (foreign key " +
                                  f"{constraint}); delete or reassign those first.", "code": state,
                                  "constraint": constraint})
    if state in ("23514", "23502", "22P02", "22003", "22007", "22008"):
        return _json(400, {"error": CONSTRAINT_MESSAGES.get(constraint, message), "code": state,
                                  "constraint": constraint})
    if state == "42501":
        if "row-level security" in message:
            message = "You cannot change this: it belongs to another user or another club."
        return _json(403, {"error": message, "code": state})
    if state == "57014":
        return _json(504, {"error": "The query took too long and was cancelled.", "code": state})
    if state == "P0002":
        return _json(404, {"error": message, "code": state})
    return _json(500, {"error": message, "code": state})


@app.exception_handler(mongo_errors.PyMongoError)
async def mongo_error(_: Request, exc: mongo_errors.PyMongoError):
    if isinstance(exc, mongo_errors.DuplicateKeyError):
        return _json(409, {"error": "Duplicate document", "code": "E11000"})
    if isinstance(exc, (mongo_errors.WriteError, mongo_errors.BulkWriteError)):
        details = getattr(exc, "details", {}) or {}
        return _json(400, {"error": "Document failed validation" if details.get("code") == 121
                                  else str(exc), "code": details.get("code")})
    if isinstance(exc, mongo_errors.ServerSelectionTimeoutError):
        return _json(503, {"error": "MongoDB is not reachable"})
    return _json(500, {"error": str(exc)})


for r in (meta, auth, recruitment, plans, ai, players, scouting, insights, bench, admin):
    app.include_router(r.router)

app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
