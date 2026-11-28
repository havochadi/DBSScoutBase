"""Activity feed entries (MongoDB capped collection activity_feed).

An entry never decides whether the action it describes succeeded:
  * actions on PostgreSQL data queue their entry in sync_outbox INSIDE the same transaction,
    so a committed change always gets its entry and app/sync.py delivers it to MongoDB later
    (retrying if MongoDB is down) - a MongoDB outage cannot make a committed change look failed;
  * actions whose primary write is MongoDB (scouting reports) log best-effort: if the entry
    cannot be written the report still counts as saved.
Audience: "public" entries appear on the public front page; "club" entries (shortlist moves,
shared plans, team reports) only to the verified staff of that club; "private" ones (private
plans and reports, logins) only to the user who acted. Admins see everything.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Literal

from psycopg.types.json import Jsonb
from pymongo.errors import PyMongoError

from app.db import PG, Principal, mongo

log = logging.getLogger("scoutbase.activity")
Audience = Literal["public", "club", "private"]


def _entry(user: Principal, action: str, audience: Audience, club_id: int | None, details: dict) -> dict:
    entry = {"user": user.username, "action": action, "audience": audience, "details": details}
    if audience == "club":
        entry["club_id"] = club_id
    return entry


def queue(db: PG, user: Principal, action: str, *, audience: Audience, club_id: int | None = None,
          **details) -> None:
    db.exec("INSERT INTO sync_outbox (topic, payload) VALUES ('activity', %s)",
            (Jsonb(_entry(user, action, audience, club_id, details)),),
            label="queue activity entry in the outbox (same transaction as the change)")


def best_effort(user: Principal, action: str, *, audience: Audience, club_id: int | None = None,
                **details) -> None:
    try:
        mongo().write("activity_feed", "insert_one",
                      {"ts": datetime.now(timezone.utc), **_entry(user, action, audience, club_id, details)},
                      label="activity feed (best-effort)")
    except PyMongoError as exc:
        log.warning("activity entry %s not recorded: %s", action, exc)


def visible_filter(user: Principal) -> dict:
    if user.role == "admin":
        return {}
    if user.username is None:
        return {"audience": "public"}
    allowed: list[dict] = [{"audience": "public"}, {"user": user.username}]
    if user.club_id is not None:
        allowed.append({"audience": "club", "club_id": user.club_id})
    return {"$or": allowed}
