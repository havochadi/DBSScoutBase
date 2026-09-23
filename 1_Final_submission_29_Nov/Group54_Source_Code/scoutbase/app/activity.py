"""Activity feed entries (MongoDB capped collection activity_feed).

An entry never decides whether the action it describes succeeded:
  * actions on PostgreSQL data queue their entry in sync_outbox INSIDE the same transaction,
    so a committed change always gets its entry and app/sync.py delivers it to MongoDB later
    (retrying if MongoDB is down) - a MongoDB outage cannot make a committed change look failed;
  * actions whose primary write is MongoDB (scouting reports) log best-effort: if the entry
    cannot be written the report still counts as saved.
Audience: "public" entries appear on the public dashboard; "private" ones (private squads and
reports, logins) only to the user who acted and to admins.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from psycopg.types.json import Jsonb
from pymongo.errors import PyMongoError

from app.db import PG, Principal, mongo

log = logging.getLogger("scoutbase.activity")


def _entry(user: Principal, action: str, public: bool, details: dict) -> dict:
    return {"user": user.username, "action": action, "audience": "public" if public else "private",
            "details": details}


def queue(db: PG, user: Principal, action: str, *, public: bool, **details) -> None:
    db.exec("INSERT INTO sync_outbox (topic, payload) VALUES ('activity', %s)",
            (Jsonb(_entry(user, action, public, details)),),
            label="queue activity entry in the outbox (same transaction as the change)")


def best_effort(user: Principal, action: str, *, public: bool, **details) -> None:
    try:
        mongo().write("activity_feed", "insert_one",
                      {"ts": datetime.now(timezone.utc), **_entry(user, action, public, details)},
                      label="activity feed (best-effort)")
    except PyMongoError as exc:
        log.warning("activity entry %s not recorded: %s", action, exc)


def visible_filter(user: Principal) -> dict:
    if user.role == "admin":
        return {}
    if user.username is None:
        return {"audience": "public"}
    return {"$or": [{"audience": "public"}, {"user": user.username}]}
