"""Scouting reports - flexible, user-generated documents in MongoDB (full CRUD), internal to a club."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app import activity, idempotency
from app.db import Principal, mongo, pg
from app.responses import oid, ok
from app.security import current_user, no_operators, optional_user

router = APIRouter(prefix="/api/reports", tags=["scouting"])
_KEY = re.compile(r"^[a-z][a-z_]{1,24}$")


def clean_tags(v: list[str]) -> list[str]:
    return sorted({re.sub(r"[^a-z0-9 \-]", "", t.lower()).strip()[:30] for t in v if t.strip()})


def check_ratings(v: dict) -> dict:
    for k, score in v.items():
        if not isinstance(k, str) or not _KEY.match(k) or not 1 <= int(score) <= 10:
            raise ValueError("ratings need lower_snake_case keys and scores 1-10")
    return {k: int(s) for k, s in v.items()}


class MatchNote(BaseModel):
    match_id: int
    note: str = Field("", max_length=300)
    rating: int | None = Field(None, ge=1, le=10)


class ReportIn(BaseModel):
    player_id: int
    overall: int = Field(ge=1, le=10)
    potential: int | None = Field(None, ge=1, le=10)
    verdict: Literal["Sign", "Monitor", "Pass"]
    summary: str = Field(min_length=10, max_length=4000)
    strengths: list[str] = Field(default_factory=list, max_length=10)
    weaknesses: list[str] = Field(default_factory=list, max_length=10)
    tags: list[str] = Field(default_factory=list, max_length=15)
    ratings: dict[str, int] = Field(default_factory=dict)
    matches_watched: list[MatchNote] = Field(default_factory=list, max_length=50)
    visibility: Literal["private", "team"] = "team"

    @field_validator("strengths", "weaknesses")
    @classmethod
    def short_items(cls, v):
        return [s.strip()[:80] for s in v if s.strip()]

    @field_validator("tags")
    @classmethod
    def _tags(cls, v):
        return clean_tags(v)

    @field_validator("ratings")
    @classmethod
    def _ratings(cls, v):
        return check_ratings(v)


class ReportPatch(BaseModel):
    version: int | None = Field(None, ge=1)          # optional optimistic check: the version the client edited
    overall: int | None = Field(None, ge=1, le=10)
    potential: int | None = Field(None, ge=1, le=10)
    verdict: Literal["Sign", "Monitor", "Pass"] | None = None
    summary: str | None = Field(None, min_length=10, max_length=4000)
    strengths: list[str] | None = Field(None, max_length=10)
    weaknesses: list[str] | None = Field(None, max_length=10)
    tags: list[str] | None = Field(None, max_length=15)
    ratings: dict[str, int] | None = None
    visibility: Literal["private", "team"] | None = None


def _visible(user: Principal) -> dict:
    """Reports are internal to a club: a "team" report is read by the verified staff of the
    author's club, a "private" one only by its author. Admins see all; visitors see none."""
    if user.role == "admin":
        return {}
    if user.user_id is None:
        return {"_id": {"$exists": False}}                # matches nothing
    allowed: list[dict] = [{"author.user_id": user.user_id}]
    if user.club_id is not None:
        allowed.append({"visibility": "team", "author.club_id": user.club_id})
    return {"$or": allowed}


def latest_verdicts(user: Principal, player_ids: list[int]) -> dict[int, dict]:
    """The newest report verdict per player that this user may read (used by the shortlist and
    the target finder: a PostgreSQL list enriched from MongoDB)."""
    if not player_ids:
        return {}
    rows = mongo().agg("scouting_reports", [
        {"$match": {**_visible(user), "player.tm_id": {"$in": player_ids}}},
        {"$sort": {"updated_at": -1}},
        {"$group": {"_id": "$player.tm_id", "verdict": {"$first": "$verdict"}, "overall": {"$first": "$overall"},
                    "potential": {"$first": "$potential"}, "reports": {"$sum": 1},
                    "avg_overall": {"$avg": "$overall"}}},
    ], label="latest report verdict per player ($sort + $group/$first)")
    return {r["_id"]: r for r in rows}


@router.get("")
def search(q: str | None = Query(None, max_length=80), verdict: Literal["Sign", "Monitor", "Pass"] | None = None,
           tag: str | None = Query(None, max_length=30), player_id: int | None = None,
           mine: bool = False, limit: int = Query(40, le=200), user: Principal = Depends(optional_user)):
    flt: dict = {**_visible(user)}
    if verdict:
        flt["verdict"] = verdict
    if tag:
        flt["tags"] = tag.lower()
    if player_id:
        flt["player.tm_id"] = player_id
    if mine and user.user_id:
        flt["author.user_id"] = user.user_id
    projection = {"revisions": 0, "idempotency": 0}
    if q:
        flt["$text"] = {"$search": q}
        projection = {"revisions": 0, "idempotency": 0, "score": {"$meta": "textScore"}}
        sort = [("score", {"$meta": "textScore"})]
        label = "full-text search ($text on weighted text index)"
    else:
        sort = [("updated_at", -1)]
        label = "list reports"
    rows = mongo().find("scouting_reports", flt, projection, sort=sort, limit=limit, label=label)
    return ok(rows)


@router.get("/stats")
def stats(user: Principal = Depends(optional_user)):
    res = mongo().agg("scouting_reports", [
        {"$match": _visible(user)},
        {"$facet": {
            "by_verdict": [{"$group": {"_id": "$verdict", "n": {"$sum": 1}, "avg_overall": {"$avg": "$overall"}}},
                           {"$sort": {"n": -1}}],
            "top_tags": [{"$unwind": "$tags"}, {"$sortByCount": "$tags"}, {"$limit": 20}],
            "by_author": [{"$group": {"_id": "$author.username", "n": {"$sum": 1}}}, {"$sort": {"n": -1}}],
            "by_source": [{"$group": {"_id": "$source", "n": {"$sum": 1}}}],
            "top_rated": [{"$sort": {"overall": -1, "potential": -1}}, {"$limit": 8},
                          {"$project": {"player": 1, "overall": 1, "potential": 1, "verdict": 1}}],
        }},
    ], label="report dashboard: $facet with $unwind + $sortByCount")
    return ok(res[0] if res else {})


@router.get("/draft/{player_id}")
def draft(player_id: int):
    """Pre-fill a report from the player's event-data percentiles (MongoDB profile)."""
    from etl.load_mongo import FEATURE_LABEL
    prof = mongo().one("player_profiles", {"tm_id": player_id}, label="event profile for draft")
    if not prof or "pct" not in prof:
        return ok(None)
    pct = prof["pct"]
    top = sorted(pct.items(), key=lambda kv: -kv[1])
    low = sorted(pct.items(), key=lambda kv: kv[1])
    return ok({
        "strengths": [f"{FEATURE_LABEL.get(k, k)} ({round(v * 100)}th pct)" for k, v in top[:3] if v >= 0.7],
        "weaknesses": [f"{FEATURE_LABEL.get(k, k)} ({round(v * 100)}th pct)" for k, v in low[:2] if v <= 0.35],
        "tags": [t.lower() for t in prof.get("style", [])],
        "overall": max(1, min(10, round(3 + 7 * sum(pct.values()) / len(pct)))),
        "context": f"{prof['matches']} matches, {int(prof['minutes'])} minutes in {', '.join(prof['competitions'])}",
    })


@router.get("/{report_id}")
def get_report(report_id: str, user: Principal = Depends(optional_user)):
    doc = mongo().one("scouting_reports", {"_id": oid(report_id), **_visible(user)}, {"idempotency": 0},
                      label="report by _id")
    if not doc:
        raise HTTPException(404, "Report not found")
    return ok(doc)


@router.post("", status_code=201)
def create(body: ReportIn, user: Principal = Depends(current_user),
           key: str | None = Depends(idempotency.header)):
    no_operators(body.ratings)
    with pg(user) as db:
        player = db.one("SELECT player_id, name, position FROM players WHERE player_id = %s", (body.player_id,),
                        label="player snapshot from PostgreSQL (cross-DB reference)")
    if not player:
        raise HTTPException(404, "Unknown player")
    now = datetime.now(timezone.utc)
    doc = body.model_dump(exclude={"player_id"})
    doc.update({"player": {"tm_id": player["player_id"], "name": player["name"], "position": player["position"]},
                "author": {"user_id": user.user_id, "username": user.username, "club_id": user.club_id},
                "source": "manual", "version": 1, "revisions": [], "created_at": now, "updated_at": now})
    if doc["potential"] is None:
        doc.pop("potential")
    digest = idempotency.request_hash(body.model_dump())
    if key is not None:
        doc["idempotency"] = {"key": key, "hash": digest}
    try:
        res = mongo().write("scouting_reports", "insert_one", doc, label="insert report ($jsonSchema validated)")
    except DuplicateKeyError:
        # the unique (author, idempotency.key) index: this request was already carried out
        prev = mongo().one("scouting_reports", {"author.user_id": user.user_id, "idempotency.key": key},
                           {"idempotency": 1}, label="replay: report created by the first attempt") if key else None
        if prev is None:
            raise
        if prev["idempotency"]["hash"] != digest:
            raise HTTPException(422, "This Idempotency-Key was already used for a different request")
        return ok({"_id": prev["_id"]})
    team = body.visibility == "team" and user.club_id is not None
    activity.best_effort(user, "report-created", audience="club" if team else "private", club_id=user.club_id,
                         player=player["name"])
    return ok({"_id": res.inserted_id})


@router.patch("/{report_id}")
def update(report_id: str, body: ReportPatch, user: Principal = Depends(current_user)):
    changes = {k: v for k, v in body.model_dump(exclude={"version"}).items() if v is not None}
    if not changes:
        raise HTTPException(400, "Nothing to update")
    if "ratings" in changes:
        try:
            changes["ratings"] = check_ratings(changes["ratings"])
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        no_operators(changes["ratings"])
    if "tags" in changes:
        changes["tags"] = clean_tags(changes["tags"])
    for key in ("strengths", "weaknesses"):
        if key in changes:
            changes[key] = [s.strip()[:80] for s in changes[key] if s.strip()]
    m = mongo()
    flt = {"_id": oid(report_id)}
    if user.role != "admin":
        flt["author.user_id"] = user.user_id              # only the author may edit
    if body.version is not None:
        flt["version"] = body.version                     # optimistic check requested by the client
    now = datetime.now(timezone.utc)

    def lit(v):                                           # user data is never evaluated as an expression
        return {"$literal": v}

    # ONE single-document update (an update pipeline, MongoDB 4.2+): the values being replaced are
    # read from the document as it is when the write is applied, so concurrent edits cannot archive
    # the same old value twice or lose an intermediate one - no separate read, no race window
    revision = {"at": lit(now), "by": lit(user.username), "version": "$version",
                "previous": {k: {"$ifNull": [f"${k}", None]} for k in changes}}
    pipeline = [
        {"$set": {"revisions": {"$slice": [{"$concatArrays": ["$revisions", [revision]]}, -20]},
                  "version": {"$add": ["$version", 1]}}},
        {"$set": {**{k: lit(v) for k, v in changes.items()}, "updated_at": lit(now)}},
    ]
    doc = m.write("scouting_reports", "find_one_and_update", flt, pipeline, projection={"idempotency": 0},
                  return_document=ReturnDocument.AFTER,
                  label="atomic update pipeline: archive previous values + bump version + $set (bounded to 20)")
    if doc is None:
        flt.pop("version", None)
        if body.version is not None and m.one("scouting_reports", flt, {"_id": 1}, label="exists?"):
            raise HTTPException(409, "This report was changed elsewhere - reload and try again")
        raise HTTPException(404, "Report not found or not yours")
    return ok(doc)


@router.delete("/{report_id}")
def delete(report_id: str, user: Principal = Depends(current_user)):
    flt = {"_id": oid(report_id)}
    if user.role != "admin":
        flt["author.user_id"] = user.user_id
    res = mongo().write("scouting_reports", "delete_one", flt, label="delete report (author or admin)")
    if not res.deleted_count:
        raise HTTPException(404, "Report not found or not yours")
    return ok({"deleted": report_id})
