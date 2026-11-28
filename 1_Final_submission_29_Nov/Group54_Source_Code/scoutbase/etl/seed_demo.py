"""Seed the demo recruitment story through the same database rules the app uses: every row
passes the pipeline state machine, the role rules and the transfer-plan triggers.

    python -m etl.seed_demo            # once, after the setup (it skips if already seeded)
    python -m etl.seed_demo --reset    # restore the demo story, e.g. before recording a demo again

Newcastle United (manager + scout):
  * a shortlist at several stages - the scout identifies and scouts, the manager shortlists,
    opens negotiations (with a maximum fee) and rejects; targets are chosen by the target
    finder itself for the club's two biggest needs, so the seed follows the data;
  * "Summer 2026 - plan A": the current squad in a 4-2-3-1, expiring veterans released or
    sold, and the top goalkeeper and attacking-midfield targets signed with that money.
Aston Villa (rival) shortlists one of the same players: neither club can see the other's list.
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone

import psycopg
from pymongo import MongoClient

from app.config import settings

PLAN = "Summer 2026 - plan A"


def as_user(conn, user: dict) -> None:
    conn.execute("SELECT set_config('app.user_id', %s, false), set_config('app.role', %s, false)",
                 (str(user["user_id"]), user["role"]))


def targets_for(conn, club: int, role: str, n: int, max_fee: int) -> list[dict]:
    return conn.execute("""SELECT player_id, name, market_value_eur FROM recruitment_targets(%s, %s, %s::bigint, NULL, 29)
                           LIMIT %s""", (club, role, max_fee, n)).fetchall()


def reset(conn, mdb) -> None:
    """Remove what the demo seed (and a recorded demo) created: the demo clubs' plans and
    shortlists, and the seeded reports. Other users' data is left alone."""
    conn.execute("DELETE FROM transfer_plans WHERE owner_id IN (SELECT user_id FROM app_users "
                 "WHERE username IN ('manager', 'scout', 'rival'))")
    conn.execute("DELETE FROM targets WHERE club_id IN (SELECT club_id FROM app_users "
                 "WHERE username IN ('manager', 'rival'))")
    conn.commit()
    mdb.scouting_reports.delete_many({"tags": "demo", "author.username": "scout"})
    # the automated tests log their throw-away plans, players and reports to the club activity
    # feed; clear those entries so the office page shows only the demo story
    test_name = {"$regex": "^pytest", "$options": "i"}
    mdb.activity_feed.delete_many({"$or": [
        {"details.name": test_name}, {"details.player": test_name}, {"user": test_name},
        {"details.player_id": {"$gte": 5_000_000}}]})            # ids of players created through the admin API
    # "report written" entries whose report has since been deleted (the tests write and remove one)
    live = {(r["author"]["username"], r["player"]["name"])
            for r in mdb.scouting_reports.find({}, {"author.username": 1, "player.name": 1})}
    stale = [a["_id"] for a in mdb.activity_feed.find({"action": "report-created"}, {"user": 1, "details.player": 1})
             if (a.get("user"), (a.get("details") or {}).get("player")) not in live]
    if stale:
        mdb.activity_feed.delete_many({"_id": {"$in": stale}})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Seed the demo recruitment story")
    ap.add_argument("--reset", action="store_true", help="remove the demo clubs' plans, shortlists, seeded reports and test activity first")
    args = ap.parse_args(argv)
    s = settings()
    with psycopg.connect(s.pg_admin_db_dsn, row_factory=psycopg.rows.dict_row) as conn:
        if args.reset:
            client = MongoClient(s.mongo_admin_uri, tz_aware=True)
            reset(conn, client[s.mongo_db])
            client.close()
            print("[demo] reset: demo plans, shortlists, seeded reports and test activity removed")
        users = {r["username"]: r for r in conn.execute(
            "SELECT user_id, username::text, role::text, club_id FROM app_users")}
        mgr, scout, rival = users["manager"], users["scout"], users["rival"]
        club = mgr["club_id"]
        if conn.execute("SELECT 1 FROM transfer_plans WHERE owner_id = %s AND name = %s",
                        (mgr["user_id"], PLAN)).fetchone():
            print("[demo] already seeded")
            return 0
        needs = [r["role_code"] for r in conn.execute("SELECT role_code FROM club_needs(%s) LIMIT 2", (club,))]
        first, second = needs[0], needs[1]
        gk = targets_for(conn, club, first, 3, 35_000_000)
        am = targets_for(conn, club, second, 3, 40_000_000)

        # --- the scout builds the list
        as_user(conn, scout)
        ids = {}
        for role, rows, notes in ((first, gk, "Top of the target finder for our biggest need."),
                                  (second, am, "Cover and competition for the No.10 role.")):
            for i, r in enumerate(rows):
                ids[r["player_id"]] = conn.execute("""
                    INSERT INTO targets (club_id, player_id, added_by, role_code, priority, notes)
                    VALUES (%s, %s, %s, %s, %s, %s) RETURNING target_id""",
                    (club, r["player_id"], scout["user_id"], role, i + 1, notes)).fetchone()["target_id"]
        conn.execute("UPDATE targets SET status = 'scouting' WHERE target_id = ANY(%s)",
                     ([ids[gk[0]["player_id"]], ids[gk[1]["player_id"]], ids[am[0]["player_id"]], ids[am[1]["player_id"]]],))
        conn.execute("UPDATE targets SET status = 'shortlisted' WHERE target_id = ANY(%s)",
                     ([ids[gk[0]["player_id"]], ids[am[0]["player_id"]]],))
        conn.execute("UPDATE targets SET status = 'rejected' WHERE target_id = %s", (ids[am[2]["player_id"]],))

        # --- the manager opens talks on the best goalkeeper, with a ceiling 10% over his value
        as_user(conn, mgr)
        ceiling = int(round(gk[0]["market_value_eur"] * 1.1, -6))
        conn.execute("UPDATE targets SET status = 'negotiating', max_fee_eur = %s WHERE target_id = %s",
                     (ceiling, ids[gk[0]["player_id"]]))
        conn.commit()

        # --- the plan: current squad, veterans out, two signings in
        plan = conn.execute("""INSERT INTO transfer_plans (owner_id, club_id, name, formation_id, budget_eur, is_shared, notes)
                               VALUES (%s, %s, %s, 2, 40000000, TRUE, %s) RETURNING plan_id""",
                            (mgr["user_id"], club, PLAN,
                             "Replace the ageing goalkeepers, add a No.10, fund it by moving on expiring veterans.")
                            ).fetchone()["plan_id"]
        conn.execute("SELECT autopick_plan(%s, true)", (plan,))
        leaving = conn.execute("""SELECT player_id, market_value_eur FROM club_squad(%s)
                                  WHERE loaned_out_to IS NULL AND age >= 31 AND contract_months <= 12""", (club,)).fetchall()
        for r in leaving:
            conn.execute("DELETE FROM plan_slots WHERE plan_id = %s AND player_id = %s", (plan, r["player_id"]))
            kind, fee = ("sell", r["market_value_eur"]) if r["market_value_eur"] >= 3_000_000 else ("release", 0)
            conn.execute("INSERT INTO plan_departures (plan_id, player_id, kind, fee_eur) VALUES (%s, %s, %s, %s)",
                         (plan, r["player_id"], kind, fee))
        slots = {r["role_code"]: r["slot_code"] for r in conn.execute(
            "SELECT DISTINCT ON (role_code) role_code, slot_code FROM formation_slots WHERE formation_id = 2 "
            "AND is_starter ORDER BY role_code, sort_order")}
        signed = 0
        for role, player in ((first, gk[0]), (second, am[0])):
            slot = slots.get(role)
            if not slot:
                continue
            conn.execute("DELETE FROM plan_slots WHERE plan_id = %s AND slot_code = %s", (plan, slot))
            try:
                with conn.transaction():
                    conn.execute("INSERT INTO plan_slots (plan_id, formation_id, slot_code, player_id) VALUES (%s, 2, %s, %s)",
                                 (plan, slot, player["player_id"]))
                signed += 1
            except psycopg.errors.RaiseException as exc:          # e.g. over budget: keep the plan valid
                print(f"   (not signed: {exc.diag.message_primary})")
        conn.execute("SELECT autopick_plan(%s, true)", (plan,))    # refill the bench
        conn.commit()

        # --- a rival club wants the same goalkeeper
        as_user(conn, rival)
        conn.execute("""INSERT INTO targets (club_id, player_id, added_by, role_code, priority, notes)
                        VALUES (%s, %s, %s, 'GK', 1, 'Long-term replacement for our No.1.')
                        ON CONFLICT DO NOTHING""", (rival["club_id"], gk[0]["player_id"], rival["user_id"]))
        conn.commit()
        conn.execute("SELECT set_config('app.user_id', '', false), set_config('app.role', '', false)")

    # --- the scout's reports on the two lead targets (MongoDB; team = Newcastle staff only)
    now = datetime.now(timezone.utc)
    reports = [
        (gk[0], 8, 9, "Sign", "Commanding in his box and quick off his line; distribution under pressure is already "
         "Premier League standard. Young enough to be our No.1 for a decade. Price is below what the model thinks "
         "he is worth.", ["shot-stopping", "claims crosses", "distribution"], ["experience in big games"],
         ["goalkeeper", "long-term", "value", "demo"]),
        (am[0], 7, 9, "Monitor", "Receives between the lines and turns quickly; final ball improving. Needs another "
         "season of minutes before he is a starter for us - watch him live twice more before a bid.",
         ["receiving on the half-turn", "press resistance"], ["final third output", "physicality"],
         ["number 10", "young", "creative", "demo"]),
    ]
    client = MongoClient(s.mongo_admin_uri, tz_aware=True)
    mdb = client[s.mongo_db]
    for player, overall, potential, verdict, summary, strengths, weaknesses, tags in reports:
        mdb.scouting_reports.insert_one({
            "player": {"tm_id": player["player_id"], "name": player["name"]},
            "author": {"user_id": scout["user_id"], "username": "scout", "club_id": club},
            "overall": overall, "potential": potential, "verdict": verdict, "summary": summary,
            "strengths": strengths, "weaknesses": weaknesses, "tags": tags, "ratings": {},
            "matches_watched": [], "visibility": "team", "source": "manual", "version": 1, "revisions": [],
            "created_at": now, "updated_at": now})
    client.close()
    print(f"[demo] Newcastle shortlist: {len(ids)} targets ({first}: {', '.join(r['name'] for r in gk)}; "
          f"{second}: {', '.join(r['name'] for r in am)}); plan '{PLAN}' with {len(leaving)} departures and "
          f"{signed} signings; one Aston Villa target")
    return 0


if __name__ == "__main__":
    sys.exit(main())
