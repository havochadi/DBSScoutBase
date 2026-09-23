"""SQL-vs-NoSQL workloads. Each workload answers the SAME question on the SAME data
in PostgreSQL and MongoDB, with the same randomly sampled parameters, so timings
are directly comparable. Used by the CLI (benchmarks/run.py) and the live
"Benchmark Lab" page (app/routers/bench.py).
"""
from __future__ import annotations

import io
import random
import re
import statistics
import string
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from bson.son import SON

# ---------------------------------------------------------------- statements
SQL_PROFILE = """
SELECT json_build_object(
  '_id', p.player_id, 'name', p.name, 'dob', p.date_of_birth, 'position', p.position,
  'club', json_build_object('id', c.club_id, 'name', c.name, 'league', c.league_id),
  'nationalities', (SELECT json_agg(co.name ORDER BY pc.is_primary DESC) FROM player_citizenships pc
                    JOIN countries co USING (country_id) WHERE pc.player_id = p.player_id),
  'market', json_build_object('current', p.market_value_eur, 'peak', p.peak_value_eur,
      'history', (SELECT json_agg(json_build_object('d', v.valuation_date, 'v', v.value_eur)
                                  ORDER BY v.valuation_date)
                  FROM market_valuations v WHERE v.player_id = p.player_id)),
  'transfers', (SELECT json_agg(json_build_object('date', t.transfer_date, 'kind', t.kind,
                      'from', fc.name, 'to', tc.name, 'fee', t.fee_eur) ORDER BY t.transfer_date)
                FROM transfers t JOIN clubs fc ON fc.club_id = t.from_club_id
                JOIN clubs tc ON tc.club_id = t.to_club_id WHERE t.player_id = p.player_id),
  'injuries', (SELECT json_agg(json_build_object('injury', i.injury, 'from', i.from_date, 'days', i.days_missed)
                               ORDER BY i.from_date) FROM injuries i WHERE i.player_id = p.player_id))
FROM players p LEFT JOIN clubs c ON c.club_id = p.current_club_id
WHERE p.player_id = %s"""

SQL_MATCH_EVENTS = """
SELECT event_id, idx, period, minute, second, type, team_id, player_id, x, y, end_x, end_y, outcome, xg, details
FROM bench.sb_events WHERE match_id = %s ORDER BY idx"""

SQL_XG_LEADERS = """
SELECT player_id, max(player) AS player, count(*) AS shots, sum(xg) AS xg,
       count(*) FILTER (WHERE outcome = 'Goal') AS goals
FROM bench.sb_events WHERE type = 'Shot'
GROUP BY player_id ORDER BY xg DESC LIMIT 20"""

SQL_PASS_NETWORK = """
SELECT player_id, (details -> 'pass' -> 'recipient' ->> 'id')::int AS recipient, count(*) AS n
FROM bench.sb_events
WHERE match_id = %s AND team_id = %s AND type = 'Pass' AND outcome = 'Complete'
GROUP BY 1, 2 HAVING count(*) >= 3 ORDER BY n DESC"""

SQL_ZONE_SHOTS = """
SELECT event_id, x, y, xg, outcome FROM bench.sb_events
WHERE type = 'Shot' AND x BETWEEN %s AND %s AND y BETWEEN %s AND %s"""

SQL_ZONE_SPATIAL = """
SELECT event_id, x, y, xg, outcome FROM bench.sb_events
WHERE type = 'Shot' AND point(x, y) <@ box(point(%s, %s), point(%s, %s))"""

SQL_ZONE_COUNT = """
SELECT count(*) FROM bench.sb_events
WHERE type = 'Pass' AND x BETWEEN %s AND %s AND y BETWEEN %s AND %s"""

SQL_GRAPH = "SELECT count(*) FROM teammate_network(%s, 2) WHERE depth > 0"

SQL_NAME_SEARCH = """
SELECT player_id, name FROM players
WHERE market_value_eur > 0 AND search_text LIKE '%%' || %s || '%%' LIMIT 50"""

SQL_POINT_UPDATE = "UPDATE bench.write_test SET outcome = %s WHERE event_id = %s"


# ---------------------------------------------------------------- context
@dataclass
class Context:
    """Parameter pools sampled once from the data so both engines see identical inputs."""
    player_ids: list[int]
    match_ids: list[int]
    match_teams: list[tuple[int, int]]
    graph_ids: list[int]
    name_fragments: list[str]
    sample_events: list[dict] = field(default_factory=list)

    @classmethod
    def build(cls, pg_conn, mdb, seed: int = 2003) -> "Context":
        rnd = random.Random(seed)
        player_ids = [d["_id"] for d in mdb.player_docs.find({}, {"_id": 1}).limit(20000)]
        rnd.shuffle(player_ids)
        matches = list(mdb.matches.find({}, {"home.team_id": 1, "away.team_id": 1}))
        match_ids = [m["_id"] for m in matches]
        match_teams = [(m["_id"], m[s]["team_id"]) for m in matches for s in ("home", "away")]
        graph_ids = [d["_id"] for d in mdb.teammate_graph.find({}, {"_id": 1}).limit(20000)]
        rnd.shuffle(graph_ids)
        names = [r[0] for r in pg_conn.execute(
            "SELECT search_text FROM players WHERE market_value_eur > 5000000 ORDER BY player_id LIMIT 3000")]
        frags = []
        for nm in rnd.sample(names, 300):
            token = max(nm.split(), key=len)
            if len(token) >= 5:
                i = rnd.randrange(0, len(token) - 3)
                frags.append(token[i:i + 4])
        return cls(player_ids[:2000], match_ids, match_teams, graph_ids[:2000], frags)


# ---------------------------------------------------------------- workload model
@dataclass
class Workload:
    key: str
    title: str
    category: str
    question: str
    sql: str
    mql: str
    params: Callable[[random.Random, Context], Any]
    pg: Callable[[Any, Any], int]
    mongo: Callable[[Any, Any], int]
    iterations: int = 60


def _box(rnd: random.Random):
    x1 = rnd.uniform(60, 110)
    y1 = rnd.uniform(0, 60)
    return (round(x1, 1), round(min(120, x1 + rnd.uniform(8, 25)), 1),
            round(y1, 1), round(min(80, y1 + rnd.uniform(10, 30)), 1))


def _rows(cur) -> int:
    return len(cur.fetchall())


WORKLOADS: list[Workload] = [
    Workload(
        "profile_read", "Player profile page", "read",
        "Load one player with club, nationalities, full value history, transfers and injuries.",
        SQL_PROFILE,
        "db.player_docs.findOne({_id: <id>})  // history, transfers, injuries embedded",
        lambda r, c: r.choice(c.player_ids),
        lambda conn, p: _rows(conn.execute(SQL_PROFILE, (p,))),
        lambda db, p: 1 if db.player_docs.find_one({"_id": p}) else 0,
        iterations=200),
    Workload(
        "match_events", "Full match event stream", "read",
        "Fetch all ~3,500 events of one match in order.",
        SQL_MATCH_EVENTS,
        "db.events.find({match_id: <id>}).sort({idx: 1})",
        lambda r, c: r.choice(c.match_ids),
        lambda conn, p: _rows(conn.execute(SQL_MATCH_EVENTS, (p,))),
        lambda db, p: len(list(db.events.find({"match_id": p}).sort("idx", 1))),
        iterations=30),
    Workload(
        "xg_leaders", "xG leaderboard (aggregation)", "aggregate",
        "Group all 823k events: top 20 players by total expected goals.",
        SQL_XG_LEADERS,
        "db.events.aggregate([{$match:{type:'Shot'}}, {$group:{_id:'$player.id', xg:{$sum:'$xg'}, ...}}, "
        "{$sort:{xg:-1}}, {$limit:20}])",
        lambda r, c: None,
        lambda conn, p: _rows(conn.execute(SQL_XG_LEADERS)),
        lambda db, p: len(list(db.events.aggregate([
            {"$match": {"type": "Shot"}},
            {"$group": {"_id": "$player.id", "player": {"$max": "$player.name"}, "shots": {"$sum": 1},
                        "xg": {"$sum": "$xg"}, "goals": {"$sum": {"$cond": ["$is_goal", 1, 0]}}}},
            {"$sort": SON([("xg", -1)])}, {"$limit": 20}]))),
        iterations=15),
    Workload(
        "pass_network", "Pass network (group by pairs)", "aggregate",
        "Completed passes between each passer/receiver pair for one team in one match.",
        SQL_PASS_NETWORK,
        "db.events.aggregate([{$match:{match_id, 'team.id', type:'Pass', outcome:'Complete'}}, "
        "{$group:{_id:{a:'$player.id', b:'$pass.recipient.id'}, n:{$sum:1}}}, {$match:{n:{$gte:3}}}])",
        lambda r, c: r.choice(c.match_teams),
        lambda conn, p: _rows(conn.execute(SQL_PASS_NETWORK, p)),
        lambda db, p: len(list(db.events.aggregate([
            {"$match": {"match_id": p[0], "team.id": p[1], "type": "Pass", "outcome": "Complete"}},
            {"$group": {"_id": {"a": "$player.id", "b": "$pass.recipient.id"}, "n": {"$sum": 1}}},
            {"$match": {"n": {"$gte": 3}}}, {"$sort": {"n": -1}}]))),
        iterations=60),
    Workload(
        "zone_shots", "Pitch-zone shots (B-tree range)", "spatial",
        "All shots inside a random rectangle, using a composite (type, x, y) B-tree in both engines.",
        SQL_ZONE_SHOTS,
        "db.events.find({type:'Shot', 'loc.0':{$gte:x1,$lte:x2}, 'loc.1':{$gte:y1,$lte:y2}})  // index {type, loc.0, loc.1}",
        lambda r, c: _box(r),
        lambda conn, p: _rows(conn.execute(SQL_ZONE_SHOTS, p)),
        lambda db, p: len(list(db.events.find(
            {"type": "Shot", "loc.0": {"$gte": p[0], "$lte": p[1]}, "loc.1": {"$gte": p[2], "$lte": p[3]}},
            {"loc": 1, "xg": 1, "outcome": 1}))),
        iterations=60),
    Workload(
        "zone_spatial", "Pitch-zone shots (spatial index)", "spatial",
        "The same rectangle query through each engine's spatial index: GiST over point(x, y) vs the 2d geohash index.",
        SQL_ZONE_SPATIAL,
        "db.events.find({loc:{$geoWithin:{$box:[[x1,y1],[x2,y2]]}}, type:'Shot'}).hint('loc_2d_type')",
        lambda r, c: _box(r),
        lambda conn, p: _rows(conn.execute(SQL_ZONE_SPATIAL, (p[0], p[2], p[1], p[3]))),
        lambda db, p: len(list(db.events.find(
            {"loc": {"$geoWithin": {"$box": [[p[0], p[2]], [p[1], p[3]]]}}, "type": "Shot"},
            {"loc": 1, "xg": 1, "outcome": 1}).hint("loc_2d_type"))),
        iterations=60),
    Workload(
        "zone_count", "Pitch-zone pass count", "spatial",
        "Count every pass that started inside a random rectangle (large result sets, count only).",
        SQL_ZONE_COUNT,
        "db.events.countDocuments({type:'Pass', 'loc.0':{$gte:x1,$lte:x2}, 'loc.1':{$gte:y1,$lte:y2}})",
        lambda r, c: _box(r),
        lambda conn, p: conn.execute(SQL_ZONE_COUNT, p).fetchone()[0],
        lambda db, p: db.events.count_documents(
            {"type": "Pass", "loc.0": {"$gte": p[0], "$lte": p[1]}, "loc.1": {"$gte": p[2], "$lte": p[3]}}),
        iterations=30),
    Workload(
        "graph_2hop", "Teammate network (2 hops)", "graph",
        "How many players are within two 'shared dressing room' hops of a player?",
        SQL_GRAPH,
        "db.teammate_graph.aggregate([{$match:{_id}}, {$graphLookup:{from:'teammate_graph', startWith:'$mates', "
        "connectFromField:'mates', connectToField:'_id', maxDepth:1, as:'reach'}}])",
        lambda r, c: r.choice(c.graph_ids),
        lambda conn, p: conn.execute(SQL_GRAPH, (p,)).fetchone()[0],
        lambda db, p: sum(1 for r in next(iter(db.teammate_graph.aggregate([
            {"$match": {"_id": p}},
            {"$graphLookup": {"from": "teammate_graph", "startWith": "$mates", "connectFromField": "mates",
                              "connectToField": "_id", "as": "reach", "maxDepth": 1}},
            {"$project": {"reach._id": 1}}])), {"reach": []})["reach"] if r["_id"] != p),   # start node excluded
        iterations=40),
    Workload(
        "name_search", "Substring name search", "search",
        "Find players whose name contains a 4-letter fragment (e.g. 'bapp').",
        SQL_NAME_SEARCH,
        "db.player_docs.find({search: {$regex: '<frag>'}}, {name: 1}).limit(50)  // same accent-free text; index on search",
        lambda r, c: r.choice(c.name_fragments),
        lambda conn, p: _rows(conn.execute(SQL_NAME_SEARCH, (p,))),
        lambda db, p: len(list(db.player_docs.find({"search": {"$regex": re.escape(p)}},
                                                   {"name": 1}).limit(50))),
        iterations=60),
]
BY_KEY = {w.key: w for w in WORKLOADS}


# ---------------------------------------------------------------- measurement
def summarise(samples: list[float]) -> dict:
    s = sorted(samples)
    p95 = s[min(len(s) - 1, int(round(0.95 * (len(s) - 1))))]
    return {"n": len(s), "median_ms": round(statistics.median(s), 3), "mean_ms": round(statistics.fmean(s), 3),
            "p95_ms": round(p95, 3), "min_ms": round(s[0], 3), "max_ms": round(s[-1], 3)}


def run_read(w: Workload, pg_conn, mdb, ctx: Context, iterations: int | None = None, seed: int = 7,
             warmup: int = 3) -> dict:
    n = iterations or w.iterations
    rnd = random.Random(seed)
    params = [w.params(rnd, ctx) for _ in range(n + warmup)]
    out = {}
    for engine, fn, target in (("postgres", w.pg, pg_conn), ("mongodb", w.mongo, mdb)):
        for p in params[:warmup]:
            fn(target, p)
        samples, rows = [], 0
        for p in params[warmup:]:
            t = time.perf_counter()
            rows += fn(target, p) or 0
            samples.append((time.perf_counter() - t) * 1000)
        out[engine] = {**summarise(samples), "avg_rows": round(rows / n, 1)}
    faster = "postgres" if out["postgres"]["median_ms"] < out["mongodb"]["median_ms"] else "mongodb"
    slow = max(out["postgres"]["median_ms"], out["mongodb"]["median_ms"])
    fast = max(min(out["postgres"]["median_ms"], out["mongodb"]["median_ms"]), 1e-6)
    out["winner"], out["speedup"] = faster, round(slow / fast, 2)
    return out


def _throughput_worker(engine: str, key: str, i: int, seconds: float, ctx: Context, pg_dsn: str,
                       mongo_uri: str, mongo_db: str, barrier, queue) -> None:
    """One closed-loop client in its own OS process (own connection, no shared GIL)."""
    w = BY_KEY[key]
    rnd = random.Random(100 + i)
    if engine == "postgres":
        import psycopg
        conn = psycopg.connect(pg_dsn, autocommit=True)
        target, fn = conn, w.pg
    else:
        from pymongo import MongoClient
        conn = MongoClient(mongo_uri)
        target, fn = conn[mongo_db], w.mongo
    try:
        fn(target, w.params(rnd, ctx))              # open the connection before the clock starts
        barrier.wait()
        n, stop = 0, time.perf_counter() + seconds
        while time.perf_counter() < stop:
            fn(target, w.params(rnd, ctx))
            n += 1
        queue.put(n)
    finally:
        conn.close()


def run_throughput(w: Workload, pg_dsn: str, mongo_uri: str, mongo_db: str, ctx: Context,
                   clients: int = 8, seconds: float = 4.0) -> dict:
    """Closed-loop throughput: `clients` independent processes issue requests back-to-back for
    `seconds`. Processes (not threads) so the Python client's GIL cannot cap either engine."""
    import multiprocessing as mp
    mpc = mp.get_context("fork")
    result = {}
    for engine in ("postgres", "mongodb"):
        barrier, queue = mpc.Barrier(clients), mpc.Queue()
        procs = [mpc.Process(target=_throughput_worker, args=(engine, w.key, i, seconds, ctx, pg_dsn,
                                                               mongo_uri, mongo_db, barrier, queue))
                 for i in range(clients)]
        for p in procs:
            p.start()
        counts = [queue.get(timeout=seconds + 120) for _ in procs]
        for p in procs:
            p.join()
        result[engine] = {"ops": sum(counts), "ops_per_sec": round(sum(counts) / seconds, 1),
                          "clients": clients, "mode": "processes"}
    return result


def sample_events(mdb, n: int) -> list[dict]:
    """Fresh copies of real events (new ids) for write benchmarks."""
    docs = list(mdb.events.find({}, {"match_id": 1, "idx": 1, "type": 1, "minute": 1, "second": 1, "team": 1,
                                     "player": 1, "loc": 1, "outcome": 1, "pass": 1, "shot": 1, "carry": 1})
                .limit(n))
    for d in docs:
        d["_id"] = str(uuid.uuid4())
    return docs


def run_bulk_insert(pg_conn, mdb, docs: list[dict]) -> dict:
    """Write throughput: PostgreSQL COPY and multi-row INSERT vs MongoDB insert_many."""
    import orjson
    rows = []
    for d in docs:
        loc = d.get("loc") or [None, None]
        details = {k: d[k] for k in ("pass", "shot", "carry") if k in d}
        rows.append((d["_id"], d["match_id"], d["idx"], d["type"], d.get("minute"), d.get("second"),
                     (d.get("team") or {}).get("id"), (d.get("player") or {}).get("id"), loc[0], loc[1],
                     d.get("outcome"), orjson.dumps(details).decode() if details else None))
    out = {}
    # PostgreSQL COPY
    pg_conn.execute("TRUNCATE bench.write_test")
    t = time.perf_counter()
    with pg_conn.cursor() as cur, cur.copy("COPY bench.write_test (event_id, match_id, idx, type, minute, second, "
                                           "team_id, player_id, x, y, outcome, details) FROM STDIN") as cp:
        for r in rows:
            cp.write_row(r)
    pg_conn.commit()
    dt = time.perf_counter() - t
    out["postgres_copy"] = {"rows": len(rows), "seconds": round(dt, 3), "rows_per_sec": round(len(rows) / dt)}
    # PostgreSQL batched INSERT (executemany uses pipeline mode in psycopg 3)
    pg_conn.execute("TRUNCATE bench.write_test")
    t = time.perf_counter()
    with pg_conn.cursor() as cur:
        cur.executemany("INSERT INTO bench.write_test (event_id, match_id, idx, type, minute, second, team_id, "
                        "player_id, x, y, outcome, details) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", rows)
    pg_conn.commit()
    dt = time.perf_counter() - t
    out["postgres_insert"] = {"rows": len(rows), "seconds": round(dt, 3), "rows_per_sec": round(len(rows) / dt)}
    # MongoDB insert_many (unordered bulk)
    mdb.bench_writes.drop()
    t = time.perf_counter()
    mdb.bench_writes.insert_many(docs, ordered=False)
    dt = time.perf_counter() - t
    out["mongodb_insert_many"] = {"rows": len(docs), "seconds": round(dt, 3), "rows_per_sec": round(len(docs) / dt)}
    return out


def run_point_updates(pg_conn, mdb, ids: list[str], ops: int = 1000) -> dict:
    """Single-row/document updates by primary key, one committed operation each.

    Durability settings differ by default, so both are measured twice:
      PostgreSQL synchronous_commit=on (WAL fsync per commit) vs off
      MongoDB    w:1 (acknowledged in memory; journal flushed every ~100 ms) vs w:1, j:true
    """
    from pymongo import WriteConcern
    rnd = random.Random(11)
    targets = [rnd.choice(ids) for _ in range(ops)]
    out = {}
    for label, sync in (("postgres_durable", "on"), ("postgres_async_commit", "off")):
        pg_conn.execute(f"SET synchronous_commit = {sync}")
        pg_conn.commit()
        lat = []
        for i, eid in enumerate(targets):
            t = time.perf_counter()
            pg_conn.execute(SQL_POINT_UPDATE, (f"v{i}", eid))
            pg_conn.commit()
            lat.append((time.perf_counter() - t) * 1000)
        out[label] = {**summarise(lat), "ops_per_sec": round(1000 / statistics.fmean(lat))}
    pg_conn.execute("SET synchronous_commit = on")
    pg_conn.commit()
    for label, wc in (("mongodb_journaled", WriteConcern(w=1, j=True)), ("mongodb_default", WriteConcern(w=1))):
        coll = mdb.bench_writes.with_options(write_concern=wc)
        lat = []
        for i, eid in enumerate(targets):
            t = time.perf_counter()
            coll.update_one({"_id": eid}, {"$set": {"outcome": f"v{i}"}})
            lat.append((time.perf_counter() - t) * 1000)
        out[label] = {**summarise(lat), "ops_per_sec": round(1000 / statistics.fmean(lat))}
    return out


def storage(pg_conn, mdb) -> dict:
    row = pg_conn.execute("""
        SELECT pg_relation_size('bench.sb_events') AS table_bytes,
               pg_indexes_size('bench.sb_events') AS index_bytes,
               pg_total_relation_size('bench.sb_events') AS total_bytes""").fetchone()
    cs = mdb.command("collStats", "events")
    return {
        "postgres": {"table_mb": round(row[0] / 1e6, 1), "index_mb": round(row[1] / 1e6, 1),
                     "total_mb": round(row[2] / 1e6, 1)},
        "mongodb": {"data_mb": round(cs["size"] / 1e6, 1), "storage_mb": round(cs["storageSize"] / 1e6, 1),
                    "index_mb": round(cs["totalIndexSize"] / 1e6, 1),
                    "total_mb": round((cs["storageSize"] + cs["totalIndexSize"]) / 1e6, 1)},
    }


def random_fragment(n: int = 4) -> str:
    return "".join(random.choice(string.ascii_lowercase) for _ in range(n))
