"""Login / registration. Credentials are checked by the authenticate() SQL function."""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.db import Principal, mongo, pg
from app.responses import ok
from app.security import current_user, issue_token

router = APIRouter(prefix="/api/auth", tags=["auth"])


class Login(BaseModel):
    username: str = Field(min_length=3, max_length=30)
    password: str = Field(min_length=1, max_length=200)


class Register(Login):
    display_name: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=8, max_length=200)


def _session(row: dict) -> dict:
    return {"token": issue_token(row["user_id"], row["username"], row["role"]),
            "user": {"user_id": row["user_id"], "username": row["username"],
                     "display_name": row["display_name"], "role": row["role"]}}


@router.post("/login")
def login(body: Login):
    with pg() as db:
        row = db.one("SELECT * FROM authenticate(%s, %s)", (body.username, body.password),
                     label="authenticate() - bcrypt check inside PostgreSQL")
    if not row:
        raise HTTPException(401, "Wrong username or password")
    mongo().write("activity_feed", "insert_one",
                  {"ts": datetime.now(timezone.utc), "user": row["username"], "action": "login"},
                  label="log activity (capped collection)")
    return ok(_session(row))


@router.post("/register")
def register(body: Register):
    with pg() as db:
        uid = db.val("SELECT register_user(%s, %s, %s)", (body.username, body.display_name, body.password),
                     label="register_user() - SECURITY DEFINER")
        row = db.one("SELECT user_id, username::text, display_name, role FROM app_users WHERE user_id = %s",
                     (uid,), label="load new user")
    mongo().write("activity_feed", "insert_one",
                  {"ts": datetime.now(timezone.utc), "user": row["username"], "action": "registered"},
                  label="log activity (capped collection)")
    return ok(_session(row))


@router.get("/me")
def me(user: Principal = Depends(current_user)):
    with pg(user) as db:
        row = db.one("""SELECT u.user_id, u.username::text, u.display_name, u.role, u.created_at,
                               u.last_login_at, c.name AS favourite_club
                        FROM app_users u LEFT JOIN clubs c ON c.club_id = u.favourite_club_id
                        WHERE u.user_id = %s""", (user.user_id,), label="current user")
    return ok(row)
