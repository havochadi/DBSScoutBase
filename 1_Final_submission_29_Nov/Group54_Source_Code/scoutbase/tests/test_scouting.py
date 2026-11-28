"""Scouting reports in MongoDB: CRUD, $jsonSchema validation, bounded revision history,
club and per-author privacy and NoSQL-injection defences."""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from pymongo.errors import WriteError

from app import db as dbmod
from tests.conftest import YAMAL, data

REPORT = {"player_id": YAMAL, "overall": 9, "potential": 10, "verdict": "Sign",
          "summary": "Generational talent on the right wing; beats full-backs at will.",
          "strengths": ["1v1 dribbling", "Final pass"], "weaknesses": ["Aerial duels"],
          "tags": ["Wonderkid", "EURO 2024!"], "ratings": {"dribbling": 10, "passing": 8}}


@pytest.fixture
def report(client, manager):
    rid = data(client.post("/api/reports", headers=manager, json=REPORT))["_id"]
    yield rid
    client.delete(f"/api/reports/{rid}", headers=manager)


def test_create_and_read_report(client, manager, report):
    doc = data(client.get(f"/api/reports/{report}", headers=manager))
    assert doc["player"]["tm_id"] == YAMAL and doc["player"]["name"] == "Lamine Yamal"   # snapshot from PostgreSQL
    assert doc["author"]["username"] == "manager"
    assert doc["tags"] == ["euro 2024", "wonderkid"]                                    # normalised
    assert doc["source"] == "manual" and doc["revisions"] == []


def test_update_keeps_revision_history(client, manager, report):
    doc = data(client.patch(f"/api/reports/{report}", headers=manager, json={"overall": 10, "verdict": "Sign"}))
    assert doc["overall"] == 10
    assert len(doc["revisions"]) == 1 and doc["revisions"][0]["previous"]["overall"] == 9


def test_revision_history_is_bounded(client, manager, report):
    for i in range(23):
        data(client.patch(f"/api/reports/{report}", headers=manager, json={"overall": 1 + i % 10}))
    doc = data(client.get(f"/api/reports/{report}", headers=manager))
    assert len(doc["revisions"]) == 20                                                 # $push + $slice: -20


def test_interleaved_edit_keeps_the_revision_chain(client, manager, report, monkeypatch):
    """A second writer commits between the first request's start and its write. Each revision
    must archive the value that was really replaced: [9, 5], not [9, 9] with 5 lost."""
    original, fired = dbmod.Mongo.write, []

    def second_writer_first(self, coll, op, *args, **kw):
        if coll == "scouting_reports" and op != "insert_one" and not fired:
            fired.append(True)
            data(client.patch(f"/api/reports/{report}", headers=manager, json={"overall": 5}))
        return original(self, coll, op, *args, **kw)

    monkeypatch.setattr(dbmod.Mongo, "write", second_writer_first)
    data(client.patch(f"/api/reports/{report}", headers=manager, json={"overall": 7}))
    monkeypatch.undo()
    doc = data(client.get(f"/api/reports/{report}", headers=manager))
    assert fired and doc["overall"] == 7
    assert [r["previous"]["overall"] for r in doc["revisions"]] == [9, 5]
    assert [r["version"] for r in doc["revisions"]] == [1, 2] and doc["version"] == 3


def test_concurrent_edits_archive_every_value_exactly_once(client, manager, report):
    values = [1, 2, 3, 4, 5, 6, 7, 8]                    # all different from the initial 9
    start = threading.Barrier(len(values))

    def edit(v):
        start.wait()
        return data(client.patch(f"/api/reports/{report}", headers=manager, json={"overall": v}))

    with ThreadPoolExecutor(len(values)) as pool:
        list(pool.map(edit, values))
    doc = data(client.get(f"/api/reports/{report}", headers=manager))
    archived = [r["previous"]["overall"] for r in doc["revisions"]]
    # every value ever held is either archived once or is the current one - none lost, none twice
    assert sorted(archived + [doc["overall"]]) == sorted([9] + values)
    assert [r["version"] for r in doc["revisions"]] == list(range(1, len(values) + 1))


def test_stale_expected_version_is_a_conflict(client, manager, report):
    v = data(client.get(f"/api/reports/{report}", headers=manager))["version"]
    data(client.patch(f"/api/reports/{report}", headers=manager, json={"version": v, "overall": 8}))
    stale = client.patch(f"/api/reports/{report}", headers=manager, json={"version": v, "overall": 3})
    assert stale.status_code == 409
    assert data(client.get(f"/api/reports/{report}", headers=manager))["overall"] == 8


def test_report_creation_is_idempotent(client, manager):
    key = {"Idempotency-Key": f"pytest-{uuid.uuid4()}"}
    first = client.post("/api/reports", headers={**manager, **key}, json=REPORT)
    retry = client.post("/api/reports", headers={**manager, **key}, json=REPORT)
    try:
        assert first.status_code == retry.status_code == 201
        assert data(first)["_id"] == data(retry)["_id"]
        other = client.post("/api/reports", headers={**manager, **key}, json={**REPORT, "overall": 2})
        assert other.status_code == 422                                          # same key, different request
        assert "idempotency" not in data(client.get(f"/api/reports/{data(first)['_id']}", headers=manager))
    finally:
        client.delete(f"/api/reports/{data(first)['_id']}", headers=manager)


def test_only_the_author_can_edit_or_delete(client, scout, report):
    assert client.patch(f"/api/reports/{report}", headers=scout, json={"overall": 1}).status_code == 404
    assert client.delete(f"/api/reports/{report}", headers=scout).status_code == 404


def test_team_reports_stay_inside_the_club(client, manager, scout, rival, report):
    assert client.get(f"/api/reports/{report}", headers=scout).status_code == 200      # a colleague
    assert client.get(f"/api/reports/{report}", headers=rival).status_code == 404      # another club
    assert client.get(f"/api/reports/{report}").status_code == 404                     # a visitor
    assert data(client.get(f"/api/reports/{report}", headers=manager))["author"]["club_id"] == 762


def test_private_reports_are_invisible_to_others(client, manager, scout):
    rid = data(client.post("/api/reports", headers=manager, json={**REPORT, "visibility": "private"}))["_id"]
    try:
        assert client.get(f"/api/reports/{rid}", headers=scout).status_code == 404
        assert client.get(f"/api/reports/{rid}").status_code == 404
        assert client.get(f"/api/reports/{rid}", headers=manager).status_code == 200
    finally:
        client.delete(f"/api/reports/{rid}", headers=manager)


@pytest.mark.parametrize("ratings", [{"$where": 5}, {"$gt": 1}, {"a.b": 3}, {"pace": 11}])
def test_operator_injection_and_bad_ratings_rejected(client, manager, ratings):
    r = client.post("/api/reports", headers=manager, json={**REPORT, "ratings": ratings})
    assert r.status_code in (400, 422)


def test_payload_validation(client, manager):
    assert client.post("/api/reports", headers=manager, json={**REPORT, "overall": 11}).status_code == 422
    assert client.post("/api/reports", headers=manager, json={**REPORT, "verdict": "Maybe"}).status_code == 422
    assert client.post("/api/reports", headers=manager, json={**REPORT, "summary": "short"}).status_code == 422
    assert client.post("/api/reports", headers=manager, json={**REPORT, "player_id": 999999999}).status_code == 404


def test_json_schema_validator_is_the_last_line_of_defence(mdb):
    """Even a client that bypasses the API cannot store an invalid report."""
    with pytest.raises(WriteError) as err:
        mdb.scouting_reports.insert_one({"player": {"tm_id": YAMAL, "name": "x"}, "author": {"user_id": 1, "username": "x"},
                                         "overall": 11, "verdict": "Sign", "summary": "x" * 20})
    assert err.value.code == 121                                                       # DocumentValidationFailure


def test_full_text_search_ranks_by_relevance(client, scout):
    items = data(client.get("/api/reports?q=progressive", headers=scout))
    assert items, "the seeded auto-draft reports mention progressive actions"
    scores = [r["score"] for r in items if "score" in r]
    assert scores == sorted(scores, reverse=True)


def test_report_statistics_facets(client, scout):
    stats = data(client.get("/api/reports/stats", headers=scout))
    assert {"by_verdict", "top_tags", "by_author", "by_source", "top_rated"} <= set(stats)   # one $facet query
