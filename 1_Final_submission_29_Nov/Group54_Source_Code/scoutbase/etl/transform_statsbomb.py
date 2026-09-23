"""Transform raw StatsBomb open data into document-ready JSON (MongoDB) and a
relational copy (PostgreSQL bench schema) of exactly the same events.

Input : data/raw/statsbomb/{competitions.json, matches/, events/, lineups/}
Output: data/processed/mongo/matches.jsonl.gz     one document per match (lineups embedded)
        data/processed/mongo/events.jsonl.gz      one document per event (~826k)
        data/processed/mongo/sb_players.json      player directory used for entity linking
        data/processed/pg/bench_matches.csv.gz    same matches, flat
        data/processed/pg/bench_events.csv.gz     same events: typed columns + JSONB payload

Document design decisions (see report section 4):
  * {id, name} reference objects for enumerations are collapsed to the name
    ("outcome": "Goal" instead of {"id": 97, "name": "Goal"}) - smaller documents
    and simpler queries; player/team references keep their ids.
  * location -> "loc": [x, y] so a MongoDB 2d index can serve pitch-zone queries.
  * a few derived fields are materialised on write (end_loc, xg, outcome,
    is_goal, progressive, key_pass) because every analytics query needs them.

Run:  python -m etl.transform_statsbomb
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

import orjson

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "raw" / "statsbomb"
OUT_M = ROOT / "data" / "processed" / "mongo"
OUT_P = ROOT / "data" / "processed" / "pg"

COMPETITIONS = {  # (competition_id, season_id) -> short key used across the app
    (43, 106): "WC2022", (55, 282): "EURO2024", (223, 282): "COPA2024",
    (1267, 107): "AFCON2023", (9, 281): "BL2324",
}
TYPE_KEY = {  # event type -> name of its type-specific sub-document
    "Pass": "pass", "Shot": "shot", "Carry": "carry", "Dribble": "dribble", "Duel": "duel",
    "Interception": "interception", "Clearance": "clearance", "Block": "block",
    "Ball Recovery": "ball_recovery", "Ball Receipt*": "ball_receipt", "Goal Keeper": "goalkeeper",
    "Foul Committed": "foul_committed", "Foul Won": "foul_won", "Miscontrol": "miscontrol",
    "50/50": "50_50", "Substitution": "substitution", "Starting XI": "tactics",
    "Tactical Shift": "tactics", "Bad Behaviour": "bad_behaviour", "Injury Stoppage": "injury_stoppage",
    "Half End": "half_end", "Half Start": "half_start", "Player Off": "player_off",
}
KEEP_OBJECT = {"recipient", "replacement", "player"}  # references keep {id, name}


def simplify(value, key=None):
    """Collapse {id, name} enumerations to their name, recursively."""
    if isinstance(value, dict):
        if set(value) == {"id", "name"} and key not in KEEP_OBJECT:
            return value["name"]
        out = {}
        for k, v in value.items():
            if k == "location":
                out["loc"] = [round(float(c), 2) for c in v[:2]]
            else:
                out[k] = simplify(v, k)
        return out
    if isinstance(value, list):
        return [simplify(v, key) for v in value]
    return value


def clamp_loc(loc):
    if not loc:
        return None
    x = min(max(float(loc[0]), 0.0), 120.0)
    y = min(max(float(loc[1]), 0.0), 80.0)
    return [round(x, 2), round(y, 2)]


def in_box(x, y):
    return x >= 102 and 18 <= y <= 62


def transform_event(e: dict, match_id: int) -> dict:
    t = e["type"]["name"]
    d = {
        "_id": e["id"], "match_id": match_id, "idx": e["index"], "period": e["period"],
        "minute": e["minute"], "second": e["second"], "ts": e["timestamp"], "type": t,
        "possession": e.get("possession"),
        "possession_team": e.get("possession_team"),
        "play_pattern": (e.get("play_pattern") or {}).get("name"),
        "team": e.get("team"),
    }
    if "player" in e:
        d["player"] = {"id": e["player"]["id"], "name": e["player"]["name"]}
    if "position" in e:
        d["position"] = e["position"]["name"]
    loc = clamp_loc(e.get("location"))
    if loc:
        d["loc"] = loc
    if e.get("duration") is not None:
        d["duration"] = round(float(e["duration"]), 3)
    for flag in ("under_pressure", "counterpress", "off_camera", "out"):
        if e.get(flag):
            d[flag] = True
    if e.get("related_events"):
        d["related"] = e["related_events"]
    key = TYPE_KEY.get(t)
    if key and e.get(key) is not None:
        d[key] = simplify(e[key], key)

    # ------------------------------------------------------- derived fields
    if t == "Pass":
        p = d.get("pass", {})
        end = clamp_loc(p.get("end_location"))
        if end:
            d["end_loc"] = end
        d["outcome"] = p.get("outcome", "Complete")        # StatsBomb omits outcome when complete
        completed = d["outcome"] == "Complete"
        if completed and loc and end:
            d["progressive"] = bool((end[0] - loc[0] >= 10 and end[0] >= 60) or
                                    (in_box(*end) and not in_box(*loc)))
            d["into_box"] = in_box(*end) and not in_box(*loc)
        if p.get("shot_assist") or p.get("goal_assist"):
            d["key_pass"] = True
    elif t == "Carry":
        end = clamp_loc(d.get("carry", {}).get("end_location"))
        if end:
            d["end_loc"] = end
            if loc:
                d["progressive"] = bool((end[0] - loc[0] >= 10 and end[0] >= 60) or
                                        (in_box(*end) and not in_box(*loc)))
                d["into_box"] = in_box(*end) and not in_box(*loc)
    elif t == "Shot":
        s = d.get("shot", {})
        end = s.get("end_location")
        if end:
            d["end_loc"] = [round(float(end[0]), 2), round(float(end[1]), 2)]
        d["xg"] = round(float(s.get("statsbomb_xg", 0.0)), 4)
        d["outcome"] = s.get("outcome")
        d["is_goal"] = d["outcome"] == "Goal"
        d["penalty"] = s.get("type") == "Penalty"
    elif t in ("Dribble", "Duel", "Interception", "Goal Keeper", "50/50"):
        sub = d.get(TYPE_KEY[t], {}) or {}
        if isinstance(sub, dict) and sub.get("outcome"):
            d["outcome"] = sub["outcome"]
    return d


def clock_to_min(s: str | None) -> float | None:
    if not s:
        return None
    mm, ss = s.split(":")
    return int(mm) + int(ss) / 60.0


def main() -> int:
    t0 = time.time()
    OUT_M.mkdir(parents=True, exist_ok=True)
    OUT_P.mkdir(parents=True, exist_ok=True)
    comps = json.loads((RAW / "competitions.json").read_text(encoding="utf-8"))
    comp_meta = {(c["competition_id"], c["season_id"]): c for c in comps}

    m_out = gzip.open(OUT_M / "matches.jsonl.gz", "wb", compresslevel=6)
    e_out = gzip.open(OUT_M / "events.jsonl.gz", "wb", compresslevel=6)
    bm_out = gzip.open(OUT_P / "bench_matches.csv.gz", "wt", encoding="utf-8", newline="")
    be_out = gzip.open(OUT_P / "bench_events.csv.gz", "wt", encoding="utf-8", newline="")
    bm = csv.writer(bm_out)
    be = csv.writer(be_out)
    bm.writerow(["match_id", "competition", "season", "match_date", "home_team_id", "home_team",
                 "away_team_id", "away_team", "home_score", "away_score"])
    be.writerow(["event_id", "match_id", "idx", "period", "minute", "second", "type", "possession",
                 "possession_team_id", "play_pattern", "team_id", "team", "player_id", "player", "position",
                 "x", "y", "end_x", "end_y", "outcome", "xg", "under_pressure", "details"])

    sb_players: dict[int, dict] = {}
    n_events = n_matches = 0
    competitions_out = []
    for (cid, sid), key in COMPETITIONS.items():
        meta = comp_meta[(cid, sid)]
        matches = json.loads((RAW / "matches" / str(cid) / f"{sid}.json").read_text(encoding="utf-8"))
        competitions_out.append({
            "_id": key, "competition_id": cid, "season_id": sid,
            "name": meta["competition_name"], "season": meta["season_name"],
            "country": meta["country_name"], "gender": meta["competition_gender"],
            "matches": len(matches),
        })
        for m in sorted(matches, key=lambda x: (x["match_date"], x["kick_off"] or "")):
            mid = m["match_id"]
            events = json.loads((RAW / "events" / f"{mid}.json").read_text(encoding="utf-8"))
            lineups = json.loads((RAW / "lineups" / f"{mid}.json").read_text(encoding="utf-8"))
            match_end = max((ev["minute"] + ev["second"] / 60.0) for ev in events) if events else 90.0

            sides = {}
            for side in ("home", "away"):
                team = m[f"{side}_team"]
                sides[team[f"{side}_team_id"]] = side
            doc = {
                "_id": mid, "competition": {"key": key, "id": cid, "name": meta["competition_name"],
                                             "season_id": sid, "season": meta["season_name"]},
                "date": m["match_date"], "kick_off": m.get("kick_off"),
                "stage": (m.get("competition_stage") or {}).get("name"),
                "week": m.get("match_week"),
                "stadium": simplify(m.get("stadium")) if m.get("stadium") else None,
                "referee": simplify(m.get("referee")) if m.get("referee") else None,
            }
            for side in ("home", "away"):
                team = m[f"{side}_team"]
                doc[side] = {
                    "team_id": team[f"{side}_team_id"], "name": team[f"{side}_team_name"],
                    "score": m.get(f"{side}_score"),
                    "managers": [{"id": mg["id"], "name": mg["name"], "country": (mg.get("country") or {}).get("name")}
                                 for mg in team.get("managers") or []],
                    "lineup": [],
                }
            for team in lineups:
                side = sides.get(team["team_id"])
                if side is None:
                    continue
                for p in team["lineup"]:
                    mins = 0.0
                    for pos in p.get("positions") or []:
                        start = clock_to_min(pos.get("from")) or 0.0
                        end = clock_to_min(pos.get("to")) or match_end
                        mins += max(0.0, end - start)
                    starter = any(pos.get("start_reason") == "Starting XI" for pos in p.get("positions") or [])
                    main_pos = None
                    if p.get("positions"):
                        main_pos = max(p["positions"], key=lambda ps: (clock_to_min(ps.get("to")) or match_end)
                                       - (clock_to_min(ps.get("from")) or 0))["position"]
                    doc[side]["lineup"].append({
                        "player_id": p["player_id"], "name": p["player_name"], "nickname": p.get("player_nickname"),
                        "jersey": p.get("jersey_number"), "country": (p.get("country") or {}).get("name"),
                        "starter": starter, "minutes": round(min(mins, match_end), 1), "position": main_pos,
                        "positions": [simplify(ps) for ps in p.get("positions") or []],
                        "cards": [simplify(c) for c in p.get("cards") or []],
                    })
                    info = sb_players.setdefault(p["player_id"], {
                        "sb_player_id": p["player_id"], "name": p["player_name"], "nickname": p.get("player_nickname"),
                        "country": (p.get("country") or {}).get("name"), "appearances": []})
                    info["appearances"].append({"match_id": mid, "date": m["match_date"], "competition": key,
                                                "team_id": team["team_id"], "team": team["team_name"],
                                                "jersey": p.get("jersey_number"), "position": main_pos,
                                                "minutes": round(mins, 1)})
            doc["tags"] = [t for t, cond in (
                ("final", (doc["stage"] or "") == "Final"),
                ("knockout", (doc["stage"] or "") not in ("Group Stage", "Regular Season", "")),
                ("extra-time", any(ev["period"] == 3 for ev in events)),
                ("penalties", any(ev["period"] == 5 for ev in events)),
            ) if cond]
            m_out.write(orjson.dumps(doc) + b"\n")
            bm.writerow([mid, meta["competition_name"], meta["season_name"], m["match_date"],
                         doc["home"]["team_id"], doc["home"]["name"], doc["away"]["team_id"], doc["away"]["name"],
                         m.get("home_score"), m.get("away_score")])
            n_matches += 1

            buf = io.BytesIO()
            for ev in events:
                d = transform_event(ev, mid)
                buf.write(orjson.dumps(d) + b"\n")
                tkey = TYPE_KEY.get(d["type"])
                details = {k: v for k, v in d.items() if k in (tkey,) or k in
                           ("related", "counterpress", "off_camera", "out", "duration", "progressive",
                            "into_box", "key_pass", "is_goal", "penalty")}
                loc = d.get("loc") or [None, None]
                end = d.get("end_loc") or [None, None]
                be.writerow([d["_id"], mid, d["idx"], d["period"], d["minute"], d["second"], d["type"],
                             d.get("possession"), (d.get("possession_team") or {}).get("id"), d.get("play_pattern"),
                             (d.get("team") or {}).get("id"), (d.get("team") or {}).get("name"),
                             (d.get("player") or {}).get("id"), (d.get("player") or {}).get("name"),
                             d.get("position"), loc[0], loc[1], end[0], end[1], d.get("outcome"), d.get("xg"),
                             "t" if d.get("under_pressure") else "f",
                             orjson.dumps(details).decode() if details else None])
                n_events += 1
            e_out.write(buf.getvalue())
        print(f"   {key:10s} {len(matches):3d} matches")

    for f in (m_out, e_out, bm_out, be_out):
        f.close()
    (OUT_M / "competitions.json").write_text(json.dumps(competitions_out, indent=1), encoding="utf-8")
    (OUT_M / "sb_players.json").write_text(json.dumps(list(sb_players.values()), ensure_ascii=False), encoding="utf-8")
    print(f"[sb] {n_matches} matches, {n_events:,} events, {len(sb_players):,} players "
          f"in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
