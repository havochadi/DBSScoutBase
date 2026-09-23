"""Build the MongoDB side of Scoutbase.

    python -m etl.load_mongo            # load (skips if already loaded)
    python -m etl.load_mongo --reset    # drop the database first

Collections
  competitions        5 tournament/season documents
  matches             233 documents, both lineups EMBEDDED (bounded arrays)
  events              ~824k heterogeneous event documents (REFERENCE match_id)
  player_match_stats  per player per match, produced by an aggregation ($out)
  player_profiles     per player, per-90 stats + percentiles + similarity vector
  player_docs         denormalised Transfermarkt players (history embedded), from PostgreSQL
  teammate_graph      adjacency lists for $graphLookup
  scouting_reports    user-generated, flexible documents ($jsonSchema validated)
  activity_feed       capped collection (fixed-size FIFO log)
"""
from __future__ import annotations

import argparse
import gzip
import json
import math
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timezone

import orjson
import psycopg
from pymongo import InsertOne, MongoClient, UpdateOne
from pymongo.errors import OperationFailure

from app.config import ROOT, settings
from mongo import pipelines as P
from mongo.schema import CAPPED, EVENT_VALIDATOR, INDEXES, MATCH_VALIDATOR, REPORT_VALIDATOR

DATA = ROOT / "data" / "processed" / "mongo"

SB_GROUP = {
    "Goalkeeper": "GK",
    **{p: "DEF" for p in ("Right Back", "Left Back", "Right Center Back", "Left Center Back", "Center Back",
                          "Right Wing Back", "Left Wing Back")},
    **{p: "MID" for p in ("Right Defensive Midfield", "Left Defensive Midfield", "Center Defensive Midfield",
                          "Right Center Midfield", "Left Center Midfield", "Center Midfield", "Right Midfield",
                          "Left Midfield", "Center Attacking Midfield", "Right Attacking Midfield",
                          "Left Attacking Midfield")},
    **{p: "ATT" for p in ("Right Wing", "Left Wing", "Right Center Forward", "Left Center Forward",
                          "Center Forward", "Secondary Striker")},
}
FEATURES = ["np_xg", "shots", "xa", "key_passes", "passes", "pass_pct", "progressive_passes",
            "progressive_carries", "passes_into_box", "crosses", "dribbles_won", "touches", "pressures",
            "tackles_won", "interceptions", "recoveries", "clearances", "aerials_won"]
GK_FEATURES = ["saves", "passes", "pass_pct", "progressive_passes", "recoveries", "clearances", "touches"]
STYLE_TAGS = [  # (tag, features whose per-90 average percentile must be >= 0.9)
    ("Finisher", ["np_xg", "shots"]), ("Creator", ["xa", "key_passes"]),
    ("Progressor", ["progressive_passes", "progressive_carries"]), ("Box-crasher", ["passes_into_box"]),
    ("Dribbler", ["dribbles_won"]), ("Presser", ["pressures"]), ("Ball-winner", ["tackles_won", "interceptions"]),
    ("Aerial threat", ["aerials_won"]), ("Metronome", ["passes", "pass_pct"]), ("Crosser", ["crosses"]),
]
FEATURE_LABEL = {
    "np_xg": "non-penalty xG", "shots": "shot volume", "xa": "expected assists", "key_passes": "key passes",
    "passes": "passing volume", "pass_pct": "pass accuracy", "progressive_passes": "progressive passing",
    "progressive_carries": "progressive carrying", "passes_into_box": "passes into the box", "crosses": "crossing",
    "dribbles_won": "dribbling", "touches": "involvement", "pressures": "pressing", "tackles_won": "tackling",
    "interceptions": "interceptions", "recoveries": "ball recoveries", "clearances": "clearances",
    "aerials_won": "aerial duels", "saves": "shot-stopping",
}


def step(label: str, t: float) -> float:
    now = time.perf_counter()
    print(f"   {label:<50s} {now - t:7.2f}s")
    return now


def create_collections(db) -> None:
    existing = set(db.list_collection_names())
    for name, validator in (("events", EVENT_VALIDATOR), ("matches", MATCH_VALIDATOR),
                            ("scouting_reports", REPORT_VALIDATOR)):
        if name not in existing:
            db.create_collection(name, validator=validator, validationLevel="strict", validationAction="error")
    for name, opts in CAPPED.items():
        if name not in existing:
            db.create_collection(name, capped=True, **opts)
    # written by the web app's least-privilege user, which may insert but not create collections
    if "benchmark_runs" not in existing:
        db.create_collection("benchmark_runs")
        db.benchmark_runs.create_index([("workload", 1), ("ts", -1)], name="workload_ts")


def load_matches_events(db, sb_map: dict[str, int]) -> tuple[int, int]:
    db.competitions.insert_many(json.loads((DATA / "competitions.json").read_text(encoding="utf-8")))
    matches = []
    with gzip.open(DATA / "matches.jsonl.gz", "rb") as fh:
        for line in fh:
            m = orjson.loads(line)
            for side in ("home", "away"):
                for p in m[side]["lineup"]:
                    p["tm_id"] = sb_map.get(str(p["player_id"]))
            matches.append(m)
    db.matches.insert_many(matches)
    comp_of = {m["_id"]: m["competition"]["key"] for m in matches}
    n, batch = 0, []
    with gzip.open(DATA / "events.jsonl.gz", "rb") as fh:
        for line in fh:
            e = orjson.loads(line)
            e["comp"] = comp_of[e["match_id"]]          # denormalised: filter by tournament without a join
            if "player" in e:
                tm = sb_map.get(str(e["player"]["id"]))
                if tm:
                    e["player"]["tm_id"] = tm
            batch.append(e)
            if len(batch) == 10000:
                db.events.insert_many(batch, ordered=False)
                n += len(batch)
                batch = []
    if batch:
        db.events.insert_many(batch, ordered=False)
        n += len(batch)
    return len(matches), n


def create_indexes(db) -> None:
    for coll, models in INDEXES.items():
        db[coll].create_indexes(models)


def build_match_summaries(db) -> None:
    rows = list(db.events.aggregate(P.MATCH_TEAM_SUMMARY, allowDiskUse=True))
    per_match = defaultdict(dict)
    for r in rows:
        per_match[r["_id"]["match_id"]][r["_id"]["team_id"]] = r
    ops = []
    for m in db.matches.find({}, {"home.team_id": 1, "away.team_id": 1}):
        teams = per_match.get(m["_id"], {})
        total_passes = sum(t["passes"] for t in teams.values()) or 1
        upd = {}
        for side in ("home", "away"):
            t = teams.get(m[side]["team_id"], {})
            upd[f"{side}.stats"] = {
                "shots": t.get("shots", 0), "on_target": t.get("on_target", 0),
                "xg": round(t.get("xg", 0.0), 2), "big_chances": t.get("big_chances", 0),
                "passes": t.get("passes", 0),
                "pass_pct": round(100 * t.get("passes_completed", 0) / max(t.get("passes", 0), 1), 1),
                "possession": round(100 * t.get("passes", 0) / total_passes, 1),
            }
        ops.append(UpdateOne({"_id": m["_id"]}, {"$set": upd}))
    db.matches.bulk_write(ops)


def build_player_match_stats(db) -> int:
    db.events.aggregate(P.PLAYER_MATCH_STATS, allowDiskUse=True)        # -> $out player_match_stats
    xa = {(r["_id"]["match_id"], r["_id"]["player_id"]): r["xa"]
          for r in db.events.aggregate(P.EXPECTED_ASSISTS, allowDiskUse=True)}
    ops = []
    for m in db.matches.find({}, {"date": 1, "competition.key": 1, "home.team_id": 1, "home.name": 1,
                                  "away.team_id": 1, "away.name": 1, "home.lineup": 1, "away.lineup": 1}):
        for side, other in (("home", "away"), ("away", "home")):
            for p in m[side]["lineup"]:
                if not p["minutes"]:
                    continue
                ops.append(UpdateOne(
                    {"match_id": m["_id"], "player.id": p["player_id"]},
                    {"$set": {"player.name": p.get("nickname") or p["name"], "player.full_name": p["name"],
                              "minutes": p["minutes"], "starter": p["starter"], "position": p["position"],
                              "group": SB_GROUP.get(p["position"] or "", "MID"), "date": m["date"],
                              "competition": m["competition"]["key"], "opponent": m[other]["name"],
                              "stats.xa": round(xa.get((m["_id"], p["player_id"]), 0.0), 4)}}))
    for i in range(0, len(ops), 2000):
        db.player_match_stats.bulk_write(ops[i:i + 2000], ordered=False)
    return db.player_match_stats.count_documents({})


def percentile_ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    n = len(values)
    i = 0
    while i < n:                      # average rank for ties
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        pr = ((i + j) / 2) / max(n - 1, 1)
        for k in range(i, j + 1):
            ranks[order[k]] = pr
        i = j + 1
    return ranks


def build_profiles(db) -> int:
    agg = {}
    for d in db.player_match_stats.find({"minutes": {"$gt": 0}}):
        pid = d["player"]["id"]
        a = agg.setdefault(pid, {"name": d["player"]["name"], "tm_id": d["player"].get("tm_id"),
                                 "minutes": 0.0, "matches": 0, "totals": Counter(), "positions": Counter(),
                                 "teams": set(), "by_comp": defaultdict(Counter)})
        a["minutes"] += d["minutes"]
        a["matches"] += 1
        a["positions"][d.get("position") or "Unknown"] += d["minutes"]
        a["teams"].add(d["team"]["name"])
        for k, v in d["stats"].items():
            a["totals"][k] += v
        bc = a["by_comp"][d["competition"]]
        bc["matches"] += 1
        bc["minutes"] += d["minutes"]
        for k in ("goals", "assists", "xg", "xa", "shots", "key_passes"):
            bc[k] += d["stats"].get(k, 0)

    docs = []
    for pid, a in agg.items():
        t = a["totals"]
        mins = a["minutes"]
        main_pos = a["positions"].most_common(1)[0][0]
        per90 = {k: (t[k] * 90.0 / mins if mins else 0.0) for k in set(FEATURES + GK_FEATURES) - {"pass_pct"}}
        per90["pass_pct"] = 100.0 * t["passes_completed"] / t["passes"] if t["passes"] else 0.0
        docs.append({
            "_id": pid, "name": a["name"], "tm_id": a["tm_id"], "group": SB_GROUP.get(main_pos, "MID"),
            "position": main_pos, "teams": sorted(a["teams"]), "competitions": sorted(a["by_comp"]),
            "matches": a["matches"], "minutes": round(mins, 1),
            "totals": {k: (round(v, 3) if isinstance(v, float) else v) for k, v in t.items()},
            "per90": {k: round(v, 3) for k, v in per90.items()},
            "by_competition": [{"competition": c, **{k: (round(v, 3) if isinstance(v, float) else v)
                                                     for k, v in s.items()}} for c, s in sorted(a["by_comp"].items())],
        })

    # percentiles within position group + standardised, L2-normalised similarity vectors
    eligible = [d for d in docs if d["minutes"] >= 270]
    for group in ("GK", "DEF", "MID", "ATT"):
        members = [d for d in eligible if d["group"] == group]
        feats = GK_FEATURES if group == "GK" else FEATURES
        if len(members) < 5:
            continue
        for f in feats:
            ranks = percentile_ranks([m["per90"][f] for m in members])
            for m, r in zip(members, ranks):
                m.setdefault("pct", {})[f] = round(r, 3)
    for feats, members in ((FEATURES, [d for d in eligible if d["group"] != "GK"]),
                           (GK_FEATURES, [d for d in eligible if d["group"] == "GK"])):
        stats = {}
        for f in feats:
            vals = [m["per90"][f] for m in members]
            mu = sum(vals) / len(vals)
            sd = math.sqrt(sum((v - mu) ** 2 for v in vals) / len(vals)) or 1.0
            stats[f] = (mu, sd)
        for m in members:
            z = [(m["per90"][f] - stats[f][0]) / stats[f][1] for f in feats]
            norm = math.sqrt(sum(v * v for v in z)) or 1.0
            m["vector"] = [round(v / norm, 5) for v in z]
            m["vector_features"] = feats
            pct = m.get("pct", {})
            m["style"] = [tag for tag, fs in STYLE_TAGS
                          if all(f in pct for f in fs) and sum(pct[f] for f in fs) / len(fs) >= 0.9]
    db.player_profiles.insert_many(docs)
    return len(docs)


def build_player_docs(db, conn) -> int:
    """Denormalise PostgreSQL rows into one document per player using SQL/JSON functions."""
    cur = conn.execute("""
        SELECT json_build_object(
            '_id', p.player_id, 'name', p.name, 'search', p.search_text, 'dob', p.date_of_birth, 'position', p.position,
            'group', p.position_group, 'foot', p.foot, 'height', p.height_cm,
            'club', json_build_object('id', c.club_id, 'name', c.name, 'league', c.league_id),
            'nationalities', (SELECT json_agg(co.name ORDER BY pc.is_primary DESC)
                              FROM player_citizenships pc JOIN countries co USING (country_id)
                              WHERE pc.player_id = p.player_id),
            'market', json_build_object(
                'current', p.market_value_eur, 'peak', p.peak_value_eur,
                'history', (SELECT json_agg(json_build_object('d', v.valuation_date, 'v', v.value_eur)
                                            ORDER BY v.valuation_date)
                            FROM market_valuations v WHERE v.player_id = p.player_id)),
            'transfers', (SELECT json_agg(json_build_object('date', t.transfer_date, 'kind', t.kind,
                                    'from', json_build_object('id', t.from_club_id, 'name', fc.name),
                                    'to', json_build_object('id', t.to_club_id, 'name', tc.name),
                                    'fee', t.fee_eur, 'value', t.market_value_eur) ORDER BY t.transfer_date)
                          FROM transfers t JOIN clubs fc ON fc.club_id = t.from_club_id
                          JOIN clubs tc ON tc.club_id = t.to_club_id WHERE t.player_id = p.player_id),
            'injuries', (SELECT json_agg(json_build_object('injury', i.injury, 'from', i.from_date,
                                    'to', i.end_date, 'days', i.days_missed) ORDER BY i.from_date)
                         FROM injuries i WHERE i.player_id = p.player_id))
        FROM players p LEFT JOIN clubs c ON c.club_id = p.current_club_id
        WHERE p.market_value_eur > 0""")

    def to_dt(s):
        return datetime.fromisoformat(s).replace(tzinfo=timezone.utc) if s else None

    n, batch = 0, []
    for (doc,) in cur:
        doc["dob"] = to_dt(doc["dob"])
        for h in doc["market"]["history"] or []:
            h["d"] = to_dt(h["d"])
        doc["market"]["history"] = doc["market"]["history"] or []
        doc["transfers"] = doc["transfers"] or []
        for t in doc["transfers"]:
            t["date"] = to_dt(t["date"])
        doc["injuries"] = doc["injuries"] or []
        for i in doc["injuries"]:
            i["from"], i["to"] = to_dt(i["from"]), to_dt(i["to"])
        batch.append(doc)
        if len(batch) == 5000:
            db.player_docs.insert_many(batch, ordered=False)
            n += len(batch)
            batch = []
    if batch:
        db.player_docs.insert_many(batch, ordered=False)
        n += len(batch)
    return n


def build_teammate_graph(db, conn) -> int:
    cur = conn.execute("""
        SELECT e.a, p.name, array_agg(DISTINCT e.b)
        FROM (SELECT player_id AS a, teammate_id AS b FROM teammate_links
              UNION ALL SELECT teammate_id, player_id FROM teammate_links) e
        JOIN players p ON p.player_id = e.a
        GROUP BY e.a, p.name""")
    batch, n = [], 0
    for pid, name, mates in cur:
        batch.append({"_id": pid, "name": name, "mates": mates})
        if len(batch) == 10000:
            db.teammate_graph.insert_many(batch, ordered=False)
            n += len(batch)
            batch = []
    if batch:
        db.teammate_graph.insert_many(batch, ordered=False)
        n += len(batch)
    return n


def seed_reports(db, conn) -> int:
    """Seed auto-generated scouting report *drafts* (clearly labelled source='auto-draft')."""
    users = dict(conn.execute("SELECT username::text, user_id FROM app_users"))
    scout = {"user_id": users.get("scout", 3), "username": "scout"}
    profiles = list(db.player_profiles.find({"tm_id": {"$ne": None}, "pct": {"$exists": True},
                                             "minutes": {"$gte": 450}}).sort("minutes", -1).limit(80))
    now = datetime.now(timezone.utc)
    docs = []
    for pr in profiles:
        pct = pr["pct"]
        top = sorted(pct.items(), key=lambda kv: -kv[1])
        low = sorted(pct.items(), key=lambda kv: kv[1])
        strengths = [f"{FEATURE_LABEL.get(k, k)} ({round(v * 100)}th pct)" for k, v in top[:3] if v >= 0.7]
        weaknesses = [f"{FEATURE_LABEL.get(k, k)} ({round(v * 100)}th pct)" for k, v in low[:2] if v <= 0.35]
        mean_pct = sum(pct.values()) / len(pct)
        overall = max(1, min(10, round(3 + 7 * mean_pct)))
        verdict = "Sign" if overall >= 7 else "Monitor" if overall >= 5 else "Pass"
        comps = ", ".join(pr["competitions"])
        summary = (f"Auto-generated draft from StatsBomb event data ({comps}; {pr['matches']} matches, "
                   f"{int(pr['minutes'])} minutes as {pr['position']}). "
                   + (f"Standout traits: {', '.join(s.split(' (')[0] for s in strengths)}. " if strengths else "")
                   + (f"Areas to monitor: {', '.join(w.split(' (')[0] for w in weaknesses)}." if weaknesses else ""))
        docs.append({
            "player": {"tm_id": pr["tm_id"], "sb_id": pr["_id"], "name": pr["name"], "position": pr["position"]},
            "author": scout, "overall": overall, "potential": min(10, overall + 1), "verdict": verdict,
            "summary": summary, "strengths": strengths, "weaknesses": weaknesses,
            "tags": [t.lower() for t in pr.get("style", [])] + [c.lower() for c in pr["competitions"]],
            "ratings": {"technique": max(1, min(10, round(2 + 8 * pct.get("dribbles_won", pct.get("passes", 0.5))))),
                        "vision": max(1, min(10, round(2 + 8 * pct.get("key_passes", pct.get("progressive_passes", 0.5))))),
                        "work_rate": max(1, min(10, round(2 + 8 * pct.get("pressures", pct.get("recoveries", 0.5)))))},
            "matches_watched": [], "visibility": "team", "source": "auto-draft",
            "revisions": [], "created_at": now, "updated_at": now,
        })
    if docs:
        db.scouting_reports.insert_many(docs)
    return len(docs)


def ensure_app_user(client, db_name: str) -> str:
    """Least-privilege MongoDB account for the API: CRUD only, no drops/admin."""
    s = settings()
    db = client[db_name]
    role = "scoutbase_rw"
    try:
        if not db.command("rolesInfo", role)["roles"]:
            db.command("createRole", role, privileges=[
                {"resource": {"db": db_name, "collection": ""},
                 "actions": ["find", "insert", "update", "remove", "collStats", "dbStats", "listCollections",
                             "listIndexes"]},
                {"resource": {"db": db_name, "collection": "bench_writes"},
                 "actions": ["find", "insert", "update", "remove", "createCollection", "dropCollection",
                             "createIndex"]},
            ], roles=[])
        if not db.command("usersInfo", s.mongo_app_user)["users"]:
            db.command("createUser", s.mongo_app_user, pwd=s.mongo_app_password, roles=[role])
        return "created/verified role scoutbase_rw + user " + s.mongo_app_user
    except OperationFailure as exc:  # e.g. connected without userAdmin rights
        return f"skipped ({exc.code}: {exc.details.get('errmsg', '')[:60]})"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Load the Scoutbase MongoDB database")
    ap.add_argument("--reset", action="store_true", help="drop the database first")
    args = ap.parse_args(argv)
    s = settings()
    client = MongoClient(s.mongo_admin_uri, tz_aware=True)
    print(f"[mongo] server {client.server_info()['version']}, database '{s.mongo_db}'")
    if args.reset:
        client.drop_database(s.mongo_db)
    db = client[s.mongo_db]
    if "events" in db.list_collection_names() and db.events.estimated_document_count() > 0:
        print("[mongo] already loaded - use --reset to rebuild. Nothing to do.")
        return 0
    t0 = t = time.perf_counter()
    sb_map = json.loads((DATA / "sb_tm_map.json").read_text(encoding="utf-8")) \
        if (DATA / "sb_tm_map.json").exists() else {}
    create_collections(db)
    nm, ne = load_matches_events(db, sb_map)
    t = step(f"insert matches ({nm}) + events ({ne:,}) [validated]", t)
    create_indexes(db)
    t = step("create indexes (compound, multikey, 2d, partial, text)", t)
    build_match_summaries(db)
    t = step("match summaries (aggregation + bulk update)", t)
    n = build_player_match_stats(db)
    t = step(f"player_match_stats ({n:,}) via $group/$out + $lookup xA", t)
    n = build_profiles(db)
    t = step(f"player_profiles ({n:,}) + percentiles + vectors", t)
    with psycopg.connect(s.pg_admin_db_dsn) as conn:
        n = build_player_docs(db, conn)
        t = step(f"player_docs ({n:,}) denormalised from PostgreSQL", t)
        n = build_teammate_graph(db, conn)
        t = step(f"teammate_graph ({n:,}) adjacency lists", t)
        n = seed_reports(db, conn)
        t = step(f"scouting_reports ({n}) auto-drafts", t)
    db.activity_feed.insert_one({"ts": datetime.now(timezone.utc), "user": "system", "action": "database-loaded",
                                 "details": {"events": ne, "matches": nm}})
    print(f"   app user: {ensure_app_user(client, s.mongo_db)}")
    stats = db.command("dbStats")
    print(f"[mongo] done in {time.perf_counter() - t0:.1f}s; data {stats['dataSize'] / 1e6:.0f} MB, "
          f"storage {stats['storageSize'] / 1e6:.0f} MB, indexes {stats['indexSize'] / 1e6:.0f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
