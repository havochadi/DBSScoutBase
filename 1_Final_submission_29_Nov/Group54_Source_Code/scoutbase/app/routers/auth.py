"""Login / registration. Credentials are checked by the authenticate() SQL function.

Every account belongs to a club's recruitment staff. A new account names its club and becomes
a scout there, but the membership is unverified: the person can work on their own targets,
while the club's shared shortlist and plans stay hidden until an admin verifies them
(row-level security reads app_staff_club(), which is NULL until then).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app import activity, sync
from app.db import Principal, pg
from app.responses import ok
from app.security import current_user, issue_token

router = APIRouter(prefix="/api/auth", tags=["auth"])

USER_SQL = """
    SELECT u.user_id, u.username::text, u.display_name, u.role, u.club_id, u.club_verified,
           c.name AS club_name, c.league_id, l.name AS league_name
    FROM app_users u
    LEFT JOIN clubs c        ON c.club_id = u.club_id
    LEFT JOIN competitions l ON l.competition_id = c.league_id
    WHERE u.user_id = %s"""


class Login(BaseModel):
    username: str = Field(min_length=3, max_length=30)
    password: str = Field(min_length=1, max_length=200)


class Register(Login):
    display_name: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=8, max_length=200)
    club_id: int | None = Field(None, ge=1)


def _session(row: dict) -> dict:
    verified = row["club_id"] if row.get("club_verified") else None
    return {"token": issue_token(row["user_id"], row["username"], row["role"], verified),
            "user": {k: row.get(k) for k in ("user_id", "username", "display_name", "role", "club_id",
                                             "club_verified", "club_name", "league_id", "league_name")}}


@router.post("/login")
def login(body: Login):
    with pg() as db:
        row = db.one("SELECT * FROM authenticate(%s, %s)", (body.username, body.password),
                     label="authenticate() - bcrypt check inside PostgreSQL")
        if not row:
            raise HTTPException(401, "Wrong username or password")
        row = db.one(USER_SQL, (row["user_id"],), label="user + club")
        # who logs in when is personal: a private entry, visible to that user and to admins
        activity.queue(db, Principal(row["user_id"], row["username"], row["role"]), "login", audience="private")
    sync.kick()
    return ok(_session(row))


@router.post("/register")
def register(body: Register):
    with pg() as db:
        uid = db.val("SELECT register_user(%s, %s, %s, 'scout', %s)",
                     (body.username, body.display_name, body.password, body.club_id),
                     label="register_user() - SECURITY DEFINER, club membership unverified")
        row = db.one(USER_SQL, (uid,), label="load new user")
        activity.queue(db, Principal(row["user_id"], row["username"], row["role"]), "registered", audience="private")
    sync.kick()
    return ok(_session(row))


@router.get("/me")
def me(user: Principal = Depends(current_user)):
    with pg(user) as db:
        row = db.one(USER_SQL.replace("u.club_verified,", "u.club_verified, u.created_at, u.last_login_at,"),
                     (user.user_id,), label="current user")
    return ok(row)
