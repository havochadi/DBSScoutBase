"""Central configuration, read from environment variables / a .env file."""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv
from psycopg.conninfo import make_conninfo

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


@dataclass(frozen=True)
class Settings:
    # PostgreSQL -------------------------------------------------------------
    pg_admin_dsn: str = _env("PG_ADMIN_DSN", "postgresql://postgres:postgres@localhost:5432/postgres")
    pg_db: str = _env("PG_DB", "scoutbase")
    pg_app_user: str = _env("PG_APP_USER", "scoutbase_app")
    pg_app_password: str = _env("PG_APP_PASSWORD", "scoutbase_app_pw")
    pg_analyst_password: str = _env("PG_ANALYST_PASSWORD", "scoutbase_analyst_pw")
    pg_pool_min: int = int(_env("PG_POOL_MIN", "2"))
    pg_pool_max: int = int(_env("PG_POOL_MAX", "12"))
    # MongoDB ----------------------------------------------------------------
    mongo_uri: str = _env("MONGO_URI", "mongodb://localhost:27017")
    mongo_admin_uri: str = _env("MONGO_ADMIN_URI", _env("MONGO_URI", "mongodb://localhost:27017"))
    mongo_db: str = _env("MONGO_DB", "scoutbase")
    mongo_app_user: str = _env("MONGO_APP_USER", "scoutbase_app")
    mongo_app_password: str = _env("MONGO_APP_PASSWORD", "scoutbase_app_pw")
    # the PostgreSQL -> MongoDB sync worker's own account (falls back to MONGO_URI without auth)
    mongo_sync_uri: str = _env("MONGO_SYNC_URI", _env("MONGO_URI", "mongodb://localhost:27017"))
    mongo_sync_user: str = _env("MONGO_SYNC_USER", "scoutbase_sync")
    mongo_sync_password: str = _env("MONGO_SYNC_PASSWORD", "scoutbase_sync_pw")
    # run the sync worker inside the web process (set 0 to run `python -m etl.sync --watch` instead)
    sync_worker: bool = _env("SYNC_WORKER", "1") not in ("0", "false", "no")
    # Web app ----------------------------------------------------------------
    jwt_secret: str = _env("JWT_SECRET", "dev-only-secret-change-me-before-deploying-scoutbase")
    jwt_hours: int = int(_env("JWT_HOURS", "12"))
    demo_password: str = _env("DEMO_PASSWORD", "Scoutbase2003!")

    @property
    def pg_admin_db_dsn(self) -> str:
        """Admin credentials, but connected to the scoutbase database."""
        return make_conninfo(self.pg_admin_dsn, dbname=self.pg_db)

    @property
    def pg_app_dsn(self) -> str:
        """Least-privilege application login (subject to row-level security)."""
        return make_conninfo(self.pg_admin_dsn, dbname=self.pg_db,
                             user=self.pg_app_user, password=self.pg_app_password)


@lru_cache
def settings() -> Settings:
    return Settings()
