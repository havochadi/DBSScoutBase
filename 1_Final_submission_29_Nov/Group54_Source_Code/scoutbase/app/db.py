"""Database access layer: a PostgreSQL connection pool and a MongoDB client.

* Every PostgreSQL request runs inside ONE transaction on a pooled connection.
  The caller's identity is pushed into the session with set_config(..., true)
  (transaction-local), which row-level security policies read via app_user_id()
  and app_role(). A statement_timeout protects the server from runaway queries.
* All SQL uses server-side parameter binding (%s placeholders) - user input is
  never concatenated into SQL text, which prevents SQL injection.
* MongoDB filters are always built by the API from typed values; raw client
  JSON is never passed to the driver (see security.no_operators).
"""
from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Iterator

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pymongo import MongoClient

from app import trace
from app.config import settings

_pool: ConnectionPool | None = None
_mongo: MongoClient | None = None


def init() -> None:
    global _pool, _mongo
    s = settings()
    if _pool is None:
        _pool = ConnectionPool(conninfo=s.pg_app_dsn, min_size=s.pg_pool_min, max_size=s.pg_pool_max,
                               kwargs={"row_factory": dict_row}, open=True, name="scoutbase")
    if _mongo is None:
        _mongo = MongoClient(s.mongo_uri, tz_aware=True, maxPoolSize=50, serverSelectionTimeoutMS=4000,
                             appname="scoutbase-api")


def close() -> None:
    global _pool, _mongo
    if _pool is not None:
        _pool.close()
        _pool = None
    if _mongo is not None:
        _mongo.close()
        _mongo = None


@dataclass
class Principal:
    user_id: int | None = None
    username: str | None = None
    role: str = "anonymous"
    club_id: int | None = None          # the club whose recruitment staff this user is (verified)


class PG:
    """Thin traced wrapper around a psycopg connection inside a transaction."""

    def __init__(self, conn):
        self.conn = conn

    def _run(self, sql: str, params: Any, label: str | None, fetch: str):
        t = time.perf_counter()
        cur = self.conn.execute(sql, params)
        if fetch == "all":
            out = cur.fetchall()
            rows = len(out)
        elif fetch == "one":
            out = cur.fetchone()
            rows = 1 if out else 0
        else:
            out = cur.rowcount
            rows = out
        trace.record("postgres", label or "sql", sql, params, (time.perf_counter() - t) * 1000, rows)
        return out

    def all(self, sql: str, params: Any = None, label: str | None = None) -> list[dict]:
        return self._run(sql, params, label, "all")

    def one(self, sql: str, params: Any = None, label: str | None = None) -> dict | None:
        return self._run(sql, params, label, "one")

    def val(self, sql: str, params: Any = None, label: str | None = None) -> Any:
        row = self._run(sql, params, label, "one")
        return next(iter(row.values())) if row else None

    def exec(self, sql: str, params: Any = None, label: str | None = None) -> int:
        return self._run(sql, params, label, "exec")


@contextmanager
def pg(user: Principal | None = None, timeout_ms: int = 15000) -> Iterator[PG]:
    """Borrow a pooled connection and run a single transaction as `user`."""
    assert _pool is not None, "database pool not initialised"
    user = user or Principal()
    with _pool.connection() as conn:
        with conn.transaction():
            conn.execute(
                "SELECT set_config('app.user_id', %s, true), set_config('app.role', %s, true), "
                "set_config('statement_timeout', %s, true)",
                ("" if user.user_id is None else str(user.user_id), user.role, str(timeout_ms)))
            yield PG(conn)


class Mongo:
    """Traced helpers over the scoutbase MongoDB database."""

    def __init__(self):
        assert _mongo is not None, "mongo client not initialised"
        self.db = _mongo[settings().mongo_db]

    def find(self, coll: str, flt: dict, projection: dict | None = None, sort: list | None = None,
             limit: int = 0, skip: int = 0, label: str | None = None) -> list[dict]:
        t = time.perf_counter()
        cur = self.db[coll].find(flt, projection)
        if sort:
            cur = cur.sort(sort)
        if skip:
            cur = cur.skip(skip)
        if limit:
            cur = cur.limit(limit)
        out = list(cur)
        cmd = {"find": coll, "filter": flt, "projection": projection, "sort": sort, "limit": limit or None}
        trace.record("mongodb", label or f"{coll}.find", cmd, None, (time.perf_counter() - t) * 1000, len(out))
        return out

    def one(self, coll: str, flt: dict, projection: dict | None = None, label: str | None = None):
        t = time.perf_counter()
        out = self.db[coll].find_one(flt, projection)
        trace.record("mongodb", label or f"{coll}.findOne", {"findOne": coll, "filter": flt,
                                                               "projection": projection},
                     None, (time.perf_counter() - t) * 1000, 1 if out else 0)
        return out

    def agg(self, coll: str, pipeline: list, label: str | None = None, **kw) -> list[dict]:
        t = time.perf_counter()
        out = list(self.db[coll].aggregate(pipeline, **kw))
        trace.record("mongodb", label or f"{coll}.aggregate", {"aggregate": coll, "pipeline": pipeline},
                     None, (time.perf_counter() - t) * 1000, len(out))
        return out

    def count(self, coll: str, flt: dict, label: str | None = None) -> int:
        t = time.perf_counter()
        out = self.db[coll].count_documents(flt)
        trace.record("mongodb", label or f"{coll}.countDocuments", {"count": coll, "query": flt},
                     None, (time.perf_counter() - t) * 1000, out)
        return out

    def write(self, coll: str, op: str, *args, label: str | None = None, **kw):
        t = time.perf_counter()
        res = getattr(self.db[coll], op)(*args, **kw)
        n = getattr(res, "modified_count", None)
        if n is None:
            n = getattr(res, "deleted_count", None)
        if n is None:
            n = 1 if getattr(res, "inserted_id", None) is not None else None
        if n is None and op.startswith("find_one_and"):
            n = 0 if res is None else 1
        trace.record("mongodb", label or f"{coll}.{op}", {op: coll, "args": list(args)}, None,
                     (time.perf_counter() - t) * 1000, n)
        return res


def mongo() -> Mongo:
    return Mongo()


def raw_pool() -> ConnectionPool:
    assert _pool is not None
    return _pool
