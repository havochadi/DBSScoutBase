"""Authentication (JWT bearer tokens) and authorisation helpers.

Passwords are verified *inside PostgreSQL* by authenticate() (pgcrypto bcrypt);
the application role cannot even read the password_hash column.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import settings
from app.db import Principal

_bearer = HTTPBearer(auto_error=False)
ROLE_RANK = {"anonymous": 0, "scout": 1, "manager": 2, "admin": 3}


def issue_token(user_id: int, username: str, role: str, club_id: int | None = None) -> str:
    """club_id is the VERIFIED club only; it scopes MongoDB content (club activity, team
    reports). PostgreSQL never trusts it: row-level security looks the membership up itself."""
    s = settings()
    now = datetime.now(timezone.utc)
    payload = {"sub": str(user_id), "usr": username, "role": role, "club": club_id, "iat": now,
               "exp": now + timedelta(hours=s.jwt_hours)}
    return jwt.encode(payload, s.jwt_secret, algorithm="HS256")


def _decode(token: str) -> Principal:
    try:
        data = jwt.decode(token, settings().jwt_secret, algorithms=["HS256"])
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or expired session") from exc
    return Principal(user_id=int(data["sub"]), username=data["usr"], role=data["role"], club_id=data.get("club"))


def optional_user(cred: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    return _decode(cred.credentials) if cred else Principal()


def current_user(cred: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if not cred:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Please log in")
    return _decode(cred.credentials)


def require_role(minimum: str):
    def dep(user: Principal = Depends(current_user)) -> Principal:
        if ROLE_RANK.get(user.role, 0) < ROLE_RANK[minimum]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires the {minimum} role")
        return user
    return dep


_SAFE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")


def no_operators(value: Any) -> Any:
    """Reject MongoDB operator injection: keys starting with '$' or containing '.'
    are refused anywhere in client-supplied objects."""
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str) or not _SAFE_KEY.match(k):
                raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Illegal field name: {k!r}")
            no_operators(v)
    elif isinstance(value, list):
        for v in value:
            no_operators(v)
    return value
