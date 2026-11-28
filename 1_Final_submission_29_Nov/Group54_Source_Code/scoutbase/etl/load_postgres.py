"""Build the PostgreSQL side of Scoutbase.

    python -m etl.load_postgres            # create database (if needed) and load
    python -m etl.load_postgres --reset    # drop + recreate the database first

Pipeline (each step is timed; timings feed the report's performance section):
  1. create database + least-privilege roles
  2. DDL: extensions, enum types, domains, tables (PK/UNIQUE/CHECK only)
  3. bulk COPY of the cleaned CSVs (data/processed/pg/*.csv.gz)
  4. derived data (club spells via LEAD() window function, data snapshot date)
  5. foreign keys (validated in one pass), secondary indexes
  6. views / materialised views, functions, triggers, seed data, the AI feature view and
     predictions table, the recruitment layer (pipeline, transfer plans, squad analysis),
     security (RLS)
  7. demo users (passwords hashed with pgcrypto bcrypt inside the database), each a member
     of a club's recruitment staff
"""
from __future__ import annotations

import argparse
import gzip
import sys
import time
from pathlib import Path

import psycopg
from psycopg import sql

from app.config import ROOT, settings

SQL_DIR = ROOT / "sql"
DATA = ROOT / "data" / "processed" / "pg"

LOAD_ORDER = [
    "countries", "competitions", "clubs", "club_affiliations", "agents", "players",
    "player_citizenships", "market_valuations", "transfers", "player_season_stats",
    "injuries", "national_teams", "national_team_careers", "teammate_links", "club_seasons",
]

NEWCASTLE, ASTON_VILLA = 762, 405
DEMO_USERS = [  # (username, display name, role, club) - club memberships are pre-verified
    ("admin", "Scoutbase Admin", "admin", None),
    ("manager", "Mikel Manager", "manager", NEWCASTLE),
    ("scout", "Sam Scout", "scout", NEWCASTLE),
    ("rival", "Riley Rival", "manager", ASTON_VILLA),     # another club: shows the data isolation
]


class Timer:
    def __init__(self):
        self.t0 = time.perf_counter()
        self.steps: list[tuple[str, float]] = []

    def step(self, label: str, since: float) -> None:
        dt = time.perf_counter() - since
        self.steps.append((label, dt))
        print(f"   {label:<48s} {dt:7.2f}s")


def run_sql_file(conn: psycopg.Connection, name: str) -> None:
    conn.execute((SQL_DIR / name).read_text(encoding="utf-8"))


def create_database_and_roles(reset: bool) -> None:
    s = settings()
    with psycopg.connect(s.pg_admin_dsn, autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (s.pg_db,)).fetchone()
        if exists and reset:
            conn.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                         "WHERE datname = %s AND pid <> pg_backend_pid()", (s.pg_db,))
            conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(s.pg_db)))
            exists = None
        if not exists:
            conn.execute(sql.SQL("CREATE DATABASE {} ENCODING 'UTF8' TEMPLATE template0")
                         .format(sql.Identifier(s.pg_db)))
        # roles are cluster-wide; create them idempotently
        for role, login, pw in (("scoutbase_readonly", False, None),
                                ("scoutbase_app", True, s.pg_app_password),
                                ("scoutbase_analyst", True, s.pg_analyst_password)):
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(sql.SQL("CREATE ROLE {} " + ("LOGIN" if login else "NOLOGIN"))
                             .format(sql.Identifier(role)))
            if pw:
                conn.execute(sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}")
                             .format(sql.Identifier(role), sql.Literal(pw)))
        conn.execute("GRANT scoutbase_readonly TO scoutbase_analyst")
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO scoutbase_app, scoutbase_readonly")
                     .format(sql.Identifier(s.pg_db)))


def copy_csv(conn: psycopg.Connection, table: str, target: tuple[str, str] | None = None) -> int:
    """Stream data/processed/pg/<table>.csv.gz into <target> (default: public.<table>) via COPY."""
    path = DATA / f"{table}.csv.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        header = fh.readline().strip()
    ident = sql.Identifier(*target) if target else sql.Identifier(table)
    cols = sql.SQL(", ").join(sql.Identifier(c) for c in header.split(","))
    stmt = sql.SQL("COPY {} ({}) FROM STDIN WITH (FORMAT csv, HEADER true, NULL '')").format(ident, cols)
    with conn.cursor() as cur, cur.copy(stmt) as cp, gzip.open(path, "rb") as fh:
        while chunk := fh.read(1 << 20):
            cp.write(chunk)
    return conn.execute(sql.SQL("SELECT count(*) FROM {}").format(ident)).fetchone()[0]


def build_spells(conn: psycopg.Connection) -> int:
    """Derive where each player was over time from the ordered transfer history."""
    conn.execute("""
        INSERT INTO player_club_spells (player_id, club_id, during, via_kind, transfer_id)
        SELECT player_id, to_club_id, daterange(transfer_date, next_date, '[)'), kind, transfer_id
        FROM (
            SELECT t.*, lead(transfer_date) OVER (PARTITION BY player_id
                                                  ORDER BY transfer_date, transfer_id) AS next_date
            FROM transfers t
        ) x
        WHERE next_date IS NULL OR next_date > transfer_date
    """)
    return conn.execute("SELECT count(*) FROM player_club_spells").fetchone()[0]


def reconcile_spells(conn: psycopg.Connection) -> tuple[int, int]:
    """Apply v_club_reconciliation's source-precedence rules to the derived spells.

    The transfer history dates each spell; the profile snapshot is authoritative for where a
    player is now. A spell is inferred from the profile only when its joined date lies between
    the last recorded move and the snapshot; statuses (retired, without club) and conflicts the
    data cannot resolve are flagged end_uncertain instead of guessed.
    Returns (spells inferred, open spells flagged)."""
    conn.execute("CREATE TEMP TABLE recon AS "
                 "SELECT player_id, profile_club_id, joined_on, category FROM v_club_reconciliation")
    closed = [r[0] for r in conn.execute("""
        UPDATE player_club_spells s SET during = daterange(lower(s.during), r.joined_on, '[)')
        FROM recon r
        WHERE r.category = 'unrecorded move (dated by profile)'
          AND s.player_id = r.player_id AND upper_inf(s.during) AND lower(s.during) < r.joined_on
        RETURNING s.player_id""")]
    inferred = conn.execute("""
        INSERT INTO player_club_spells (player_id, club_id, during, via_kind, source)
        SELECT player_id, profile_club_id, daterange(joined_on, NULL, '[)'), 'Transfer', 'profile'
        FROM recon WHERE category = 'unrecorded move (dated by profile)' AND player_id = ANY(%s)""",
                            (closed,)).rowcount
    flagged = conn.execute("""
        UPDATE player_club_spells s SET end_uncertain = TRUE
        FROM recon r
        WHERE r.category IN ('retired', 'without club or unknown', 'unresolved conflict')
          AND s.player_id = r.player_id AND upper_inf(s.during)""").rowcount
    conn.execute("DROP TABLE recon")
    return inferred, flagged


def seed_demo_users(conn: psycopg.Connection) -> None:
    s = settings()
    conn.execute("SELECT set_config('app.role', 'system', false)")
    for username, display, role, club in DEMO_USERS:
        if not conn.execute("SELECT 1 FROM app_users WHERE username = %s", (username,)).fetchone():
            conn.execute("SELECT register_user(%s, %s, %s, %s::user_role, %s)",
                         (username, display, s.demo_password, role, club))
    conn.execute("SELECT set_config('app.role', '', false)")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Load the Scoutbase PostgreSQL database")
    ap.add_argument("--reset", action="store_true", help="drop and recreate the database")
    args = ap.parse_args(argv)
    s = settings()
    tm = Timer()
    print(f"[pg] target database '{s.pg_db}'")

    t = time.perf_counter()
    create_database_and_roles(args.reset)
    tm.step("database + roles", t)

    with psycopg.connect(s.pg_admin_db_dsn, autocommit=True) as conn:
        if conn.execute("SELECT to_regclass('public.players')").fetchone()[0] is not None:
            print("[pg] schema already exists - use --reset to rebuild. Nothing to do.")
            return 0
        t = time.perf_counter()
        run_sql_file(conn, "01_extensions_types.sql")
        run_sql_file(conn, "02_tables.sql")
        tm.step("DDL (types, domains, tables)", t)

        total = 0
        for table in LOAD_ORDER:
            t = time.perf_counter()
            n = copy_csv(conn, table)
            total += n
            tm.step(f"COPY {table} ({n:,} rows)", t)

        t = time.perf_counter()
        as_of = conn.execute("SELECT max(valuation_date) FROM market_valuations").fetchone()[0]
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('data_as_of', %s) "
                     "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value", (as_of.isoformat(),))
        # database-level setting read by data_as_of(); SET also applies it to this session
        conn.execute(sql.SQL("ALTER DATABASE {} SET scoutbase.data_as_of = {}").format(
            sql.Identifier(s.pg_db), sql.Literal(as_of.isoformat())))
        conn.execute(sql.SQL("SET scoutbase.data_as_of = {}").format(sql.Literal(as_of.isoformat())))
        n = build_spells(conn)
        total += n
        tm.step(f"derive player_club_spells ({n:,} rows)", t)

        for label, fname in (("foreign keys (bulk validation)", "03_foreign_keys.sql"),
                             ("secondary indexes", "04_indexes.sql"),
                             ("views + materialised views", "05_views.sql")):
            t = time.perf_counter()
            run_sql_file(conn, fname)
            tm.step(label, t)

        # before 06 creates the audit/outbox triggers: this is part of the load, not a change
        t = time.perf_counter()
        inferred, flagged = reconcile_spells(conn)
        tm.step(f"reconcile club history ({inferred} inferred, {flagged:,} flagged)", t)

        for label, fname in (("functions + triggers", "06_functions_triggers.sql"),
                             ("app seed data (formations ...)", "07_seed_app.sql"),
                             ("AI feature view + valuations table", "08_ai.sql"),
                             ("recruitment layer (pipeline, plans, analysis)", "09_recruitment.sql"),
                             ("bench schema", "10_bench.sql"),
                             ("security: grants + RLS", "11_security.sql")):
            t = time.perf_counter()
            run_sql_file(conn, fname)
            tm.step(label, t)

        t = time.perf_counter()
        seed_demo_users(conn)
        conn.execute("ANALYZE")
        tm.step("demo users + ANALYZE", t)

        size = conn.execute("SELECT pg_size_pretty(pg_database_size(current_database()))").fetchone()[0]
    print(f"[pg] loaded {total:,} rows; database size {size}; "
          f"total {time.perf_counter() - tm.t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
