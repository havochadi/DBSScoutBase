"""Data-quality report: club-history reconciliation and the quality of the player links.

    python -m etl.data_quality

Writes data/quality/: summary.json, club_reconciliation.csv (every disagreement between a
player's profile club and the transfer history, with its category) and link_review_sample.csv
(links to check by hand), and prints the summary.

Club history - the load applied the rules of v_club_reconciliation (sql/05_views.sql):
statuses (retired, without club) and conflicts the data cannot settle are flagged
(player_club_spells.end_uncertain); a move is inferred (source 'profile') only when the
profile dates it.

Player links - the linker's confidence (etl/link_players.py) is a heuristic score built from
name similarity plus club and national-team context; it is not a probability of being right.
Quality is therefore measured with evidence the linker never used:
  * position: StatsBomb's minutes-weighted position group vs Transfermarkt's; a goalkeeper
    linked to an outfield player (or the reverse) is almost certainly a wrong link;
  * shirt number: the number worn at a national-team tournament vs Transfermarkt's
    national-team number (agreement is strong support: chance agreement is about 1 in 25);
  * namesakes: other Transfermarkt players of the same nationality with the same name, the
    cases where the name alone could not decide.
A stratified sample (borderline scores, namesakes, position conflicts, random links, unmatched
players) goes to link_review_sample.csv with this evidence side by side, for manual review.
Verdicts are kept in link_review_verdicts.csv (by StatsBomb id, so re-running this script keeps
them) and summarised per stratum; only the random stratum estimates precision, with a Wilson
95% interval - the other strata are deliberately biased towards likely errors.
"""
from __future__ import annotations

import csv
import json
import math
import random
import sys
from collections import Counter, defaultdict

import psycopg
from pymongo import MongoClient

from app.config import ROOT, settings

OUT = ROOT / "data" / "quality"
SB_GROUP_TO_TM = {"GK": "Goalkeeper", "DEF": "Defender", "MID": "Midfield", "ATT": "Attack"}


def club_reconciliation(conn) -> dict:
    rows = conn.execute("""SELECT player_id, name, profile_club, last_move_club, last_move_date, joined_on, category
                           FROM v_club_reconciliation ORDER BY category, player_id""").fetchall()
    with open(OUT / "club_reconciliation.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["player_id", "name", "profile_club", "last_recorded_move_to", "last_move_date", "profile_joined_on",
                    "category"])
        w.writerows(rows)
    players = conn.execute("SELECT count(DISTINCT player_id) FROM transfers WHERE transfer_date <= data_as_of()"
                           ).fetchone()[0]
    spells = dict(conn.execute("""SELECT CASE WHEN source = 'profile' THEN 'inferred_from_profile'
                                              WHEN end_uncertain THEN 'open_end_uncertain' ELSE 'recorded' END, count(*)
                                  FROM player_club_spells GROUP BY 1""").fetchall())
    return {"snapshot": str(conn.execute("SELECT data_as_of()").fetchone()[0]),
            "players_with_a_move_by_then": players, "disagreements": len(rows),
            "by_category": dict(Counter(r[-1] for r in rows).most_common()), "club_spells": spells}


def link_evidence(conn, mdb) -> list[dict]:
    """One row per StatsBomb player, with the link and the independent evidence about it."""
    links = {r[0]: {"sb_player_id": r[0], "sb_name": r[1], "sb_nickname": r[2], "sb_country": r[3], "method": r[4],
                    "confidence": float(r[5]) if r[5] is not None else None, "tm_id": r[6]}
             for r in conn.execute("SELECT sb_player_id, sb_name, sb_nickname, sb_country, method, confidence, "
                                   "player_id FROM sb_player_links")}
    tm = {r[0]: r for r in conn.execute("""
        WITH names AS (SELECT lower(f_unaccent(p.name)) AS k, pc.country_id, count(*) AS n
                       FROM players p JOIN player_citizenships pc USING (player_id) GROUP BY 1, 2)
        SELECT p.player_id, p.name, p.full_name, p.date_of_birth, p.position, p.position_group::text,
               (SELECT string_agg(co.name, ', ' ORDER BY pc2.is_primary DESC) FROM player_citizenships pc2
                JOIN countries co USING (country_id) WHERE pc2.player_id = p.player_id),
               coalesce(nm.n, 1) - 1
        FROM players p
        LEFT JOIN player_citizenships pc ON pc.player_id = p.player_id AND pc.is_primary
        LEFT JOIN names nm ON nm.k = lower(f_unaccent(p.name)) AND nm.country_id = pc.country_id
        WHERE p.player_id = ANY(%s)""", ([v["tm_id"] for v in links.values() if v["tm_id"]],))}
    profiles = {d["_id"]: d for d in mdb.player_profiles.find({}, {"group": 1, "position": 1, "teams": 1,
                                                                    "competitions": 1, "minutes": 1})}
    # shirt numbers worn at national-team tournaments, and Transfermarkt's national-team numbers
    nt_of_team = dict(conn.execute("SELECT sb_team_id, national_team_id FROM sb_team_links "
                                   "WHERE national_team_id IS NOT NULL").fetchall())
    shirt_tm = {(r[0], r[1]): r[2] for r in conn.execute("SELECT player_id, national_team_id, shirt_number "
                                                         "FROM national_team_careers WHERE shirt_number IS NOT NULL")}
    worn = defaultdict(Counter)                     # sb player -> Counter((national team, jersey))
    for m in mdb.matches.find({"competition.key": {"$ne": "BL2324"}}, {"home": 1, "away": 1}):
        for side in ("home", "away"):
            nt = nt_of_team.get(m[side]["team_id"])
            for p in m[side]["lineup"]:
                if nt and p.get("jersey"):
                    worn[p["player_id"]][(nt, p["jersey"])] += 1
    rows = []
    for sb_id, link in links.items():
        prof = profiles.get(sb_id, {})
        row = {**link, "sb_position": prof.get("position"), "sb_group": prof.get("group"),
               "sb_teams": ", ".join(prof.get("teams", [])), "sb_competitions": ", ".join(prof.get("competitions", [])),
               "sb_minutes": prof.get("minutes")}
        shirt = worn[sb_id].most_common(1)
        row["sb_shirt"] = shirt[0][0][1] if shirt else None
        t = tm.get(link["tm_id"])
        if t:
            row.update(tm_name=t[1], tm_full_name=t[2], tm_dob=t[3], tm_position=t[4], tm_group=t[5],
                       tm_nationalities=t[6], namesakes=t[7],
                       tm_shirt=shirt_tm.get((link["tm_id"], shirt[0][0][0])) if shirt else None)
        rows.append(row)
    return rows


def link_quality(rows: list[dict]) -> dict:
    linked = [r for r in rows if r["tm_id"]]
    with_group = [r for r in linked if r.get("sb_group") and r.get("tm_group")]
    gk_conflicts = [r for r in with_group if (r["sb_group"] == "GK") != (r["tm_group"] == "Goalkeeper")]
    shirts = [r for r in linked if r.get("sb_shirt") and r.get("tm_shirt")]
    conf = [r["confidence"] for r in linked]
    return {
        "statsbomb_players": len(rows), "linked": len(linked), "unmatched": len(rows) - len(linked),
        "heuristic_confidence": {"mean": round(sum(conf) / len(conf), 3), "min": min(conf),
                                 "note": "a score, not a measured probability of a correct link"},
        "position_group": {"compared": len(with_group),
                           "same_group": sum(SB_GROUP_TO_TM[r["sb_group"]] == r["tm_group"] for r in with_group),
                           "goalkeeper_conflicts": len(gk_conflicts)},
        "national_team_shirt": {"compared": len(shirts),
                                "same_number": sum(r["sb_shirt"] == r["tm_shirt"] for r in shirts)},
        "links_with_namesakes": sum(1 for r in linked if r.get("namesakes")),
    }


def review_sample(conn, rows: list[dict], seed: int = 2003) -> list[dict]:
    rnd = random.Random(seed)
    linked = [r for r in rows if r["tm_id"]]
    picked: dict[int, str] = {}

    def take(group, reason, n=None):
        group = [r for r in group if r["sb_player_id"] not in picked]
        for r in (group if n is None else rnd.sample(group, min(n, len(group)))):
            picked[r["sb_player_id"]] = reason

    take([r for r in linked if r.get("sb_group") and r.get("tm_group")
          and (r["sb_group"] == "GK") != (r["tm_group"] == "Goalkeeper")], "goalkeeper conflict")
    take(sorted(linked, key=lambda r: r["confidence"])[:15], "lowest confidence")
    take([r for r in linked if r.get("namesakes")], "namesake(s) of the same nationality", 15)
    take(linked, "random link", 20)
    take([r for r in rows if not r["tm_id"]], "unmatched", 10)
    out = []
    for r in rows:
        if r["sb_player_id"] not in picked:
            continue
        flags = []
        if r.get("sb_group") and r.get("tm_group") and SB_GROUP_TO_TM[r["sb_group"]] != r["tm_group"]:
            flags.append(f"position {r['sb_group']} vs {r['tm_group']}")
        if r.get("sb_shirt") and r.get("tm_shirt"):
            flags.append("shirt agrees" if r["sb_shirt"] == r["tm_shirt"] else f"shirt {r['sb_shirt']} vs {r['tm_shirt']}")
        if not r["tm_id"]:            # best Transfermarkt namesake, to judge whether a link was missed
            best = conn.execute("""SELECT p.player_id, p.name, p.date_of_birth, p.position,
                                          similarity(p.search_text, lower(f_unaccent(%(q)s))) AS s
                                   FROM players p WHERE p.search_text %% lower(f_unaccent(%(q)s))
                                   ORDER BY s DESC LIMIT 1""", {"q": r["sb_name"]}).fetchone()
            if best:
                r = {**r, "best_candidate": f"{best[1]} (#{best[0]}, born {best[2]}, {best[3]}, similarity {best[4]:.2f})"}
        out.append({"reason": picked[r["sb_player_id"]], **r, "evidence": "; ".join(flags),
                    "verdict (correct / wrong / unsure)": "", "reviewer notes": ""})
    return out


def wilson(k: int, n: int, z: float = 1.96) -> list[float]:
    """95% Wilson score interval for a proportion k/n (sound at k = n, unlike p ± 2 se)."""
    p = k / n
    centre, spread = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return [round((centre - spread) / (1 + z * z / n), 3), round((centre + spread) / (1 + z * z / n), 3)]


def review_results(sample: list[dict]) -> dict:
    by_reason: dict[str, Counter] = defaultdict(Counter)
    for r in sample:
        by_reason[r["reason"]][r["verdict (correct / wrong / unsure)"] or "not reviewed"] += 1
    out = {"by_reason": {k: dict(v) for k, v in by_reason.items()}}
    rnd = by_reason.get("random link", Counter())
    judged = rnd["correct"] + rnd["wrong"]
    if judged:
        out["precision_random_links"] = {"correct": rnd["correct"], "judged": judged,
                                         "estimate": round(rnd["correct"] / judged, 3),
                                         "wilson_95": wilson(rnd["correct"], judged)}
    return out


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    s = settings()
    mdb = MongoClient(s.mongo_admin_uri)[s.mongo_db]
    with psycopg.connect(s.pg_admin_db_dsn) as conn:
        summary = {"club_history": club_reconciliation(conn)}
        rows = link_evidence(conn, mdb)
        summary["player_links"] = link_quality(rows)
        sample = review_sample(conn, rows)
    verdicts_file = OUT / "link_review_verdicts.csv"
    verdicts = {}
    if verdicts_file.exists():
        with open(verdicts_file, encoding="utf-8") as fh:
            verdicts = {int(v["sb_player_id"]): v for v in csv.DictReader(fh)}
    for r in sample:
        v = verdicts.get(r["sb_player_id"])
        if v:
            r["verdict (correct / wrong / unsure)"] = v["verdict"]
            r["reviewer notes"] = f"{v['notes']} [{v['reviewed_by']}]"
    fields = ["reason", "sb_player_id", "sb_name", "sb_nickname", "sb_country", "sb_position", "sb_teams",
              "sb_competitions", "sb_shirt", "method", "confidence", "tm_id", "tm_name", "tm_full_name", "tm_dob",
              "tm_position", "tm_nationalities", "tm_shirt", "namesakes", "best_candidate", "evidence",
              "verdict (correct / wrong / unsure)", "reviewer notes"]
    with open(OUT / "link_review_sample.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(sample)
    summary["player_links"]["review_sample"] = {"rows": len(sample), "file": "data/quality/link_review_sample.csv",
                                                **review_results(sample)}
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1, default=str), encoding="utf-8")
    print(json.dumps(summary, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
