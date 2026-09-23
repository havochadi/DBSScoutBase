"""Entity resolution: link StatsBomb players/teams to Transfermarkt players/clubs.

The two sources share no identifiers, so we match on evidence:
  1. candidates  : Transfermarkt players holding the StatsBomb player's nationality
  2. name score  : 0.6*token_set_ratio + 0.4*token_sort_ratio over accent-stripped
                   names (StatsBomb full name / nickname vs Transfermarkt name / full name)
  3. context     : + registered at the linked club on the match date (club matches)
                   + senior caps for that country (national-team matches)
                   + plausible age on the match date, a current market value
  4. decision    : accept when name >= 72 and total >= 85; keep links 1:1

Writes: sb_player_links + sb_team_links (PostgreSQL) and
        data/processed/mongo/sb_tm_map.json (used when loading MongoDB).
Run:    python -m etl.link_players
"""
from __future__ import annotations

import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date

import psycopg
from rapidfuzz import fuzz, process
from unidecode import unidecode

from app.config import ROOT, settings

MONGO_DIR = ROOT / "data" / "processed" / "mongo"


def norm(s: str | None) -> str:
    if not s:
        return ""
    s = unidecode(s).lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def name_score(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return 0.6 * fuzz.token_set_ratio(a, b) + 0.4 * fuzz.token_sort_ratio(a, b)


def main() -> int:
    t0 = time.time()
    s = settings()
    sb_players = json.loads((MONGO_DIR / "sb_players.json").read_text(encoding="utf-8"))
    with psycopg.connect(s.pg_admin_db_dsn) as conn:
        countries = conn.execute("SELECT country_id, name, sb_name FROM countries").fetchall()
        sb_to_country = {}
        for cid, name, sb_name in countries:
            sb_to_country[name] = cid
            if sb_name:
                sb_to_country[sb_name] = cid
        rows = conn.execute("""
            SELECT p.player_id, p.name, p.full_name, p.date_of_birth, coalesce(p.market_value_eur, 0),
                   pc.country_id
            FROM players p JOIN player_citizenships pc USING (player_id)
            WHERE p.date_of_birth IS NULL OR p.date_of_birth >= DATE '1975-01-01'
        """).fetchall()
        by_country: dict[int, list[dict]] = defaultdict(list)
        for pid, name, full, dob, value, cid in rows:
            by_country[cid].append({"id": pid, "n": norm(name), "f": norm(full), "dob": dob, "value": value})
        caps = defaultdict(dict)  # player -> {country_id: caps}
        for pid, cid, n in conn.execute("""
                SELECT c.player_id, nt.country_id, c.caps FROM national_team_careers c
                JOIN national_teams nt USING (national_team_id) WHERE nt.is_senior"""):
            caps[pid][cid] = n
        senior_team = dict(conn.execute("SELECT country_id, national_team_id FROM national_teams WHERE is_senior"))

        # ------------------------------------------------ team links (clubs)
        bl_clubs = conn.execute("""
            SELECT DISTINCT c.club_id, c.name FROM club_seasons cs JOIN clubs c USING (club_id)
            WHERE cs.competition_id = 'L1' AND cs.season_start = 2023""").fetchall()
        club_names = {cid: norm(n) for cid, n in bl_clubs}
        teams: dict[int, dict] = {}
        for p in sb_players:
            for a in p["appearances"]:
                t = teams.setdefault(a["team_id"], {"name": a["team"], "comps": Counter(), "countries": Counter()})
                t["comps"][a["competition"]] += 1
                t["countries"][p["country"]] += 1
        team_links = {}
        for tid, t in teams.items():
            is_club = t["comps"].most_common(1)[0][0] == "BL2324"
            if is_club:
                best = process.extractOne(norm(t["name"]), club_names, scorer=fuzz.token_set_ratio)
                team_links[tid] = {"name": t["name"], "club_id": best[2] if best and best[1] >= 70 else None,
                                   "national_team_id": None}
            else:
                cid = sb_to_country.get(t["countries"].most_common(1)[0][0])
                team_links[tid] = {"name": t["name"], "club_id": None,
                                   "national_team_id": senior_team.get(cid), "country_id": cid}

        # club spells, to verify "was this player at that club on that date?"
        linked_clubs = [v["club_id"] for v in team_links.values() if v["club_id"]]
        spells = defaultdict(list)
        for pid, club, lo, hi in conn.execute("""
                SELECT player_id, club_id, lower(during), upper(during) FROM player_club_spells
                WHERE club_id = ANY(%s)""", (linked_clubs,)):
            spells[pid].append((club, lo, hi))

    # -------------------------------------------------------- player matching
    results = []
    for p in sb_players:
        cid = sb_to_country.get(p["country"])
        cands = by_country.get(cid, [])
        q_names = {norm(p["nickname"]), norm(p["name"])} - {""}
        first = min(a["date"] for a in p["appearances"])
        match_date = date.fromisoformat(first)
        club_ctx = [(team_links[a["team_id"]]["club_id"], date.fromisoformat(a["date"]))
                    for a in p["appearances"] if team_links.get(a["team_id"], {}).get("club_id")]
        idx = set()
        choices_n = [c["n"] for c in cands]
        choices_f = [c["f"] for c in cands]
        for q in q_names:
            for choices in (choices_n, choices_f):
                for _, sc, i in process.extract(q, choices, scorer=fuzz.token_set_ratio, limit=6, score_cutoff=60):
                    idx.add(i)
        scored = []
        for i in idx:
            c = cands[i]
            ns = max(name_score(q, t) for q in q_names for t in (c["n"], c["f"]) if t)
            if q_names & {c["n"]}:
                ns = min(100.0, ns + 5)                     # exact normalised match
            ctx = 0.0
            if c["dob"]:
                age = (match_date - c["dob"]).days / 365.25
                ctx += 0 if 15 <= age <= 45 else -40
            if caps.get(c["id"], {}).get(cid, 0) > 0:
                ctx += 8
            if c["value"] > 0:
                ctx += 2
            for club, d in club_ctx:
                if any(sc == club and lo <= d and (hi is None or d < hi) for sc, lo, hi in spells.get(c["id"], [])):
                    ctx += 15
                    break
            scored.append((ns + ctx, ns, c["id"]))
        scored.sort(reverse=True)
        best = scored[0] if scored else None
        ok = bool(best and best[1] >= 72 and best[0] >= 85)
        margin = best[0] - scored[1][0] if len(scored) > 1 else 50.0
        conf = min(1.0, (best[0] / 110.0)) * (1.0 if margin >= 5 else 0.85) if ok else None
        results.append({"sb": p, "tm_id": best[2] if ok else None, "total": best[0] if best else 0,
                        "confidence": round(conf, 3) if conf else None})

    # enforce 1:1 (keep the stronger claim)
    owner: dict[int, dict] = {}
    for r in sorted(results, key=lambda r: -r["total"]):
        if r["tm_id"] is None:
            continue
        if r["tm_id"] in owner:
            r["tm_id"], r["confidence"] = None, None
        else:
            owner[r["tm_id"]] = r

    matched = sum(r["tm_id"] is not None for r in results)
    with psycopg.connect(s.pg_admin_db_dsn) as conn:
        conn.execute("TRUNCATE sb_player_links, sb_team_links")
        with conn.cursor() as cur:
            cur.executemany("""
                INSERT INTO sb_player_links (sb_player_id, player_id, sb_name, sb_nickname, sb_country, method, confidence)
                VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                [(r["sb"]["sb_player_id"], r["tm_id"], r["sb"]["name"], r["sb"]["nickname"], r["sb"]["country"],
                  "auto" if r["tm_id"] else "unmatched", r["confidence"]) for r in results])
            cur.executemany("INSERT INTO sb_team_links (sb_team_id, sb_team_name, club_id, national_team_id) "
                            "VALUES (%s, %s, %s, %s)",
                            [(tid, v["name"], v["club_id"], v["national_team_id"]) for tid, v in team_links.items()])
    mapping = {str(r["sb"]["sb_player_id"]): r["tm_id"] for r in results if r["tm_id"]}
    (MONGO_DIR / "sb_tm_map.json").write_text(json.dumps(mapping), encoding="utf-8")
    team_map = {str(k): v for k, v in team_links.items()}
    (MONGO_DIR / "sb_team_map.json").write_text(json.dumps(team_map, default=str), encoding="utf-8")
    print(f"[link] matched {matched}/{len(results)} StatsBomb players ({matched / len(results):.1%}); "
          f"{sum(1 for v in team_links.values() if v['club_id'] or v['national_team_id'])}/{len(team_links)} teams "
          f"in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
