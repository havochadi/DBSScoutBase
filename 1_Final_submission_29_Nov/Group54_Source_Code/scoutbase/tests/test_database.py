"""Constraints and features enforced inside the databases themselves - checked with
direct connections, so they hold no matter which client writes the data.
Every PostgreSQL test runs in a transaction that the fixture rolls back."""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import psycopg
import pytest
from psycopg import errors
from pymongo import MongoClient
from pymongo.errors import OperationFailure, WriteError

from app.config import settings
from tests.conftest import BARCELONA, HAALAND, MAN_CITY, MBAPPE, REAL_MADRID


# ------------------------------------------------------------------ integrity constraints
def test_exclusion_constraint_blocks_overlapping_club_spells(pg_admin):
    with pytest.raises(errors.ExclusionViolation):
        pg_admin.execute("INSERT INTO player_club_spells (player_id, club_id, during, via_kind, source) "
                         "VALUES (%s, %s, daterange('2023-01-01', '2023-06-30'), 'Transfer', 'profile')",
                         (HAALAND, BARCELONA))


def test_spell_provenance_must_be_consistent(pg_admin):
    """A spell sourced from a transfer must reference it; an inferred one must not."""
    with pytest.raises(errors.CheckViolation):
        pg_admin.execute("INSERT INTO player_club_spells (player_id, club_id, during, via_kind) "
                         "VALUES (%s, %s, daterange('1990-01-01', '1990-06-30'), 'Transfer')", (HAALAND, BARCELONA))


def test_transfer_must_change_club(pg_admin):
    with pytest.raises(errors.CheckViolation):
        pg_admin.execute("INSERT INTO transfers (player_id, season_start, transfer_date, from_club_id, to_club_id, kind) "
                         "VALUES (%s, 2025, '2025-07-01', %s, %s, 'Transfer')", (HAALAND, MAN_CITY, MAN_CITY))


def test_loan_fee_cap(pg_admin):
    with pytest.raises(errors.CheckViolation):
        pg_admin.execute("INSERT INTO transfers (player_id, season_start, transfer_date, from_club_id, to_club_id, kind, "
                         "fee_eur) VALUES (%s, 2025, '2025-07-01', %s, %s, 'Loan', 60000000)",
                         (HAALAND, MAN_CITY, REAL_MADRID))


def test_money_domain_rejects_negative_values(pg_admin):
    with pytest.raises(errors.CheckViolation):
        pg_admin.execute("INSERT INTO market_valuations (player_id, valuation_date, value_eur) "
                         "VALUES (%s, '2025-09-01', -1)", (HAALAND,))


def test_only_one_primary_citizenship(pg_admin):
    with pytest.raises(errors.UniqueViolation):
        pg_admin.execute("""INSERT INTO player_citizenships (player_id, country_id, is_primary)
                            SELECT %s, country_id, TRUE FROM countries
                            WHERE country_id NOT IN (SELECT country_id FROM player_citizenships WHERE player_id = %s)
                            LIMIT 1""", (HAALAND, HAALAND))


def test_peak_value_check(pg_admin):
    with pytest.raises(errors.CheckViolation):
        pg_admin.execute("UPDATE players SET peak_value_eur = 1 WHERE player_id = %s", (HAALAND,))


def test_restrict_on_club_delete(pg_admin):
    with pytest.raises(errors.ForeignKeyViolation):
        pg_admin.execute("DELETE FROM clubs WHERE club_id = %s", (BARCELONA,))


def test_bcrypt_hashes_only(pg_admin):
    with pytest.raises(errors.CheckViolation):
        pg_admin.execute("UPDATE app_users SET password_hash = 'plaintext' WHERE username = 'scout'")


# ------------------------------------------------------------------ triggers, partitions, generated columns
def test_valuation_trigger_updates_player_and_partition_routing(pg_admin):
    pg_admin.execute("INSERT INTO market_valuations (player_id, valuation_date, value_eur) VALUES (%s, %s, %s)",
                     (MBAPPE, "2025-12-31", 250_000_000))
    value, peak = pg_admin.execute("SELECT market_value_eur, peak_value_eur FROM players WHERE player_id = %s",
                                   (MBAPPE,)).fetchone()
    assert value == 250_000_000 and peak == 250_000_000
    part = pg_admin.execute("SELECT tableoid::regclass::text FROM market_valuations "
                            "WHERE player_id = %s AND valuation_date = '2012-06-30'", (MBAPPE,)).fetchone()
    newest = pg_admin.execute("SELECT tableoid::regclass::text FROM market_valuations "
                              "WHERE player_id = %s AND valuation_date = '2025-12-31'", (MBAPPE,)).fetchone()
    assert newest[0] == "market_valuations_p2025"
    assert part is None or part[0] == "market_valuations_p2010"


def test_partition_pruning(pg_admin):
    plan = "\n".join(r[0] for r in pg_admin.execute(
        "EXPLAIN SELECT count(*) FROM market_valuations WHERE valuation_date >= DATE '2025-01-01'"))
    assert "market_valuations_p2025" in plan and "market_valuations_p2000" not in plan


def test_generated_search_column_is_accent_free(pg_admin):
    text = pg_admin.execute("SELECT search_text FROM players WHERE player_id = %s", (MBAPPE,)).fetchone()[0]
    assert "mbappe" in text


def test_audit_trigger_records_changes(pg_admin):
    pg_admin.execute("SELECT set_config('app.user_id', '1', true)")
    pg_admin.execute("UPDATE players SET height_cm = 179 WHERE player_id = %s", (MBAPPE,))
    op, key = pg_admin.execute("SELECT operation, row_key FROM audit_log ORDER BY audit_id DESC LIMIT 1").fetchone()
    assert op == "UPDATE" and str(MBAPPE) in str(key)


def test_record_transfer_function_is_atomic(pg_admin):
    pg_admin.execute("SELECT set_config('app.user_id', '1', true), set_config('app.role', 'admin', true)")
    tid = pg_admin.execute("SELECT record_transfer(%s, %s, %s, %s, 'Transfer', %s)",
                           (HAALAND, REAL_MADRID, "2025-09-15", 200_000_000, 210_000_000)).fetchone()[0]
    club, value = pg_admin.execute("SELECT current_club_id, market_value_eur FROM players WHERE player_id = %s",
                                   (HAALAND,)).fetchone()
    assert tid and club == REAL_MADRID and value == 210_000_000
    open_spell = pg_admin.execute("SELECT club_id FROM player_club_spells WHERE player_id = %s AND upper_inf(during)",
                                  (HAALAND,)).fetchone()
    assert open_spell[0] == REAL_MADRID


def test_ratings_materialised_view_range(pg_admin):
    lo, hi = pg_admin.execute("SELECT min(rating), max(rating) FROM mv_player_ratings").fetchone()
    assert 40 <= lo <= hi <= 99


# ------------------------------------------------------------------ least privilege and row-level security
def test_app_role_cannot_read_password_hashes(pg_app):
    with pytest.raises(errors.InsufficientPrivilege):
        pg_app.execute("SELECT password_hash FROM app_users")


def test_app_role_cannot_bypass_admin_only_tables(pg_app):
    pg_app.execute("SELECT set_config('app.user_id', '3', true), set_config('app.role', 'scout', true)")
    with pytest.raises((errors.InsufficientPrivilege, errors.CheckViolation)):
        pg_app.execute("INSERT INTO clubs (club_id, name) VALUES (999999999, 'Hackers FC')")


def _as(pg_app, username, role):
    pg_app.rollback()
    pg_app.execute("SELECT set_config('app.user_id', (SELECT user_id::text FROM app_users WHERE username = %s), true),"
                   " set_config('app.role', %s, true)", (username, role))


def test_row_level_security_is_scoped_to_the_club(pg_app):
    """The same queries, no WHERE clause: each person sees their own club's recruitment data."""
    def visible(sql):
        return {r[0] for r in pg_app.execute(sql)}
    _as(pg_app, "manager", "manager")
    mgr = (visible("SELECT club_id FROM targets"), visible("SELECT name FROM transfer_plans"))
    _as(pg_app, "scout", "scout")
    sc = (visible("SELECT club_id FROM targets"), visible("SELECT name FROM transfer_plans"))
    _as(pg_app, "rival", "manager")
    rv = (visible("SELECT club_id FROM targets"), visible("SELECT name FROM transfer_plans"))
    _as(pg_app, "admin", "admin")
    adm = (visible("SELECT club_id FROM targets"), visible("SELECT name FROM transfer_plans"))
    assert mgr[0] == sc[0] == {762} and rv[0] == {405}            # the seeded shortlists
    assert "Summer 2026 - plan A" in mgr[1] and "Summer 2026 - plan A" in sc[1]   # shared with colleagues
    assert "Summer 2026 - plan A" not in rv[1]                    # ... never with another club
    assert mgr[0] | rv[0] <= adm[0] and mgr[1] <= adm[1]


def test_users_cannot_change_their_own_club(pg_app):
    _as(pg_app, "scout", "scout")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        pg_app.execute("UPDATE app_users SET club_id = 405, club_verified = true WHERE user_id = app_user_id()")
    pg_app.rollback()
    _as(pg_app, "scout", "scout")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        pg_app.execute("SELECT set_user_club(app_user_id(), 405)")


def test_authenticate_function_verifies_bcrypt(pg_app):
    ok = pg_app.execute("SELECT * FROM authenticate('manager', 'Scoutbase2003!')").fetchall()
    bad = pg_app.execute("SELECT * FROM authenticate('manager', 'wrong')").fetchall()
    assert len(ok) == 1 and not bad


# ------------------------------------------------------------------ MongoDB side
def test_event_validator_rejects_bad_documents(mdb):
    with pytest.raises(WriteError) as err:
        mdb.events.insert_one({"_id": "pytest-bad", "match_id": 1, "idx": 1, "period": 1, "minute": 200,
                               "second": 0, "type": "Pass", "team": {"id": 1, "name": "x"}})
    assert err.value.code == 121


def _real_event(mdb, event_type: str) -> dict:
    """A copy of a real event under a new id and an unused position in its match."""
    doc = mdb.events.find_one({"type": event_type})
    doc.update(_id=f"pytest-{uuid.uuid4()}", idx=10_000_000 + uuid.uuid4().int % 1_000_000)
    return doc


@pytest.mark.parametrize("event_type", ["Pass", "Shot", "Carry", "Pressure", "Half Start"])
def test_real_events_pass_the_validator(mdb, event_type):
    doc = _real_event(mdb, event_type)
    mdb.events.insert_one(doc)
    mdb.events.delete_one({"_id": doc["_id"]})


@pytest.mark.parametrize("event_type, change", [
    ("Pass", lambda e: e.update(type="Teleport")),                     # not a StatsBomb event type
    ("Pass", lambda e: e["team"].update(id="1")),                      # team id must be an int
    ("Pass", lambda e: e["team"].pop("name")),
    ("Pass", lambda e: e.update(loc=[60, 100])),                       # y beyond the 80-wide pitch
    ("Pass", lambda e: e.update(loc=[121, 40])),                       # x beyond the 120-long pitch
    ("Pass", lambda e: e.update(loc=[60, 40, 1])),                     # a point has two coordinates
    ("Pass", lambda e: e.update(end_loc=[60, -1])),
    ("Pass", lambda e: e.pop("pass")),                                 # a pass needs its pass payload
    ("Pass", lambda e: e.update(xg=0.2)),                              # xG belongs to shots only
    ("Shot", lambda e: e.pop("xg")),
    ("Shot", lambda e: e.pop("shot")),
    ("Shot", lambda e: e.update(xg=1.5)),
    ("Carry", lambda e: e.pop("end_loc")),
])
def test_event_validator_rejects_malformed_documents(mdb, event_type, change):
    """Written straight to MongoDB, bypassing the API: the validator is the last line of defence."""
    doc = _real_event(mdb, event_type)
    change(doc)
    with pytest.raises(WriteError) as err:
        mdb.events.insert_one(doc)
    assert err.value.code == 121                                          # DocumentValidationFailure


def _report_doc() -> dict:
    now = datetime.now(timezone.utc)
    return {"player": {"tm_id": MBAPPE, "name": "x"}, "author": {"user_id": 2, "username": "manager"},
            "overall": 5, "verdict": "Pass", "summary": "x" * 20, "visibility": "team", "source": "manual",
            "version": 1, "revisions": [], "created_at": now, "updated_at": now}


def test_well_formed_report_passes_the_validator(mdb):
    rid = mdb.scouting_reports.insert_one(_report_doc()).inserted_id
    mdb.scouting_reports.delete_one({"_id": rid})


@pytest.mark.parametrize("change", [
    lambda d: d.pop("visibility"),                         # the privacy filter reads it: must be present
    lambda d: d.update(visibility="everyone"),
    lambda d: d["author"].update(user_id="2"),              # the edit filter compares it to an int
    lambda d: d["author"].pop("username"),
    lambda d: d.pop("version"),
    lambda d: d.update(revisions=[{"at": "yesterday", "by": "x"}]),
])
def test_report_validator_guards_the_fields_authorisation_uses(mdb, change):
    doc = _report_doc()
    change(doc)
    with pytest.raises(WriteError) as err:
        mdb.scouting_reports.insert_one(doc)
    assert err.value.code == 121


@pytest.fixture(scope="module")
def mdb_web():
    """The web API's own MongoDB account."""
    c = MongoClient(settings().mongo_uri, serverSelectionTimeoutMS=5000)
    yield c[settings().mongo_db]
    c.close()


@pytest.mark.parametrize("coll", ["events", "matches", "player_match_stats", "player_profiles", "player_docs",
                                  "teammate_graph"])
def test_web_account_cannot_modify_imported_or_derived_data(mdb_web, coll):
    with pytest.raises(OperationFailure) as err:
        mdb_web[coll].update_one({}, {"$set": {"pytest": 1}})
    assert err.value.code == 13                                            # Unauthorized
    assert mdb_web[coll].find_one({}) is not None                           # reading is allowed


def test_web_account_can_write_user_content(mdb_web):
    rid = mdb_web.scouting_reports.insert_one(_report_doc()).inserted_id
    mdb_web.scouting_reports.delete_one({"_id": rid})


def test_activity_feed_is_capped(mdb):
    stats = mdb.command("collStats", "activity_feed")
    assert stats["capped"] is True and stats["max"] == 5000


def test_expected_indexes_exist(mdb):
    names = {i["name"] for i in mdb.events.list_indexes()}
    assert {"match_idx", "type_x_y", "loc_2d_type", "shots_by_xg", "player_type"} <= names
    partial = next(i for i in mdb.events.list_indexes() if i["name"] == "shots_by_xg")
    assert partial["partialFilterExpression"] == {"type": "Shot"}


def test_embedded_lineups_and_multikey_lookup(mdb):
    match = mdb.matches.find_one({"home.lineup.0": {"$exists": True}})
    pid = match["home"]["lineup"][0]["player_id"]
    plan = mdb.matches.find({"home.lineup.player_id": pid}).explain()["queryPlanner"]["winningPlan"]
    assert "home_lineup_player" in str(plan)
