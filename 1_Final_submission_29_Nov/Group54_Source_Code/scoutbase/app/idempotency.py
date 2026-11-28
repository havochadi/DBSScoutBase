"""Idempotency keys for POST requests that create something (transfer plans, targets, players, reports).

A client that did not see the response - a timeout, a dropped connection, a double click -
can repeat the request with the same Idempotency-Key header and get the first result back
instead of creating a duplicate. For PostgreSQL-backed endpoints the key is claimed in the
same transaction as the insert, so exactly one of two concurrent requests with one key
does the work (the other waits on the key's primary key, then replays the stored response).
"""
from __future__ import annotations

import hashlib
import json

from fastapi import Header, HTTPException
from psycopg.types.json import Jsonb

from app.db import PG


def header(idempotency_key: str | None = Header(None, min_length=8, max_length=100)) -> str | None:
    return idempotency_key


def request_hash(body) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


def claim(db: PG, key: str | None, endpoint: str, body) -> dict | None:
    """Claim the key inside the caller's transaction. Returns the stored response when the
    key was already used for this request (the caller must replay it), otherwise None."""
    if key is None:
        return None
    digest = request_hash(body)
    claimed = db.one("""INSERT INTO idempotency_keys (user_id, key, endpoint, request_hash)
                        VALUES (app_user_id(), %s, %s, %s) ON CONFLICT (user_id, key) DO NOTHING
                        RETURNING key""", (key, endpoint, digest), label="claim idempotency key")
    if claimed:
        return None
    prev = db.one("SELECT endpoint, request_hash, response FROM idempotency_keys "
                  "WHERE user_id = app_user_id() AND key = %s", (key,), label="replay idempotency key")
    if prev["endpoint"] != endpoint or prev["request_hash"] != digest:
        raise HTTPException(422, "This Idempotency-Key was already used for a different request")
    return prev["response"]


def store(db: PG, key: str | None, response: dict) -> None:
    if key is not None:
        db.exec("UPDATE idempotency_keys SET response = %s WHERE user_id = app_user_id() AND key = %s",
                (Jsonb(response), key), label="store response for the idempotency key")
