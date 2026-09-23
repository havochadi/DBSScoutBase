"""Seed demo application data (squads, watchlist) through the same database
functions the app uses - so every row passes the squad-builder triggers.

    python -m etl.seed_demo
"""
from __future__ import annotations

import sys

import psycopg

from app.config import settings

SQUADS = [  # owner, name, formation, budget, max per club, public, bench, max age, notes
    ("manager", "Moneyball XI", 1, 150_000_000, 2, True, False, None,
     "Best value-for-money starting XI the auto-picker can find for EUR 150m."),
    ("manager", "Galacticos 2025", 2, 2_500_000_000, 3, True, True, None,
     "A EUR 2.5bn budget: the best 18 the club-limit rule allows."),
    ("scout", "U21 Wonderkids", 5, 300_000_000, 2, False, False, 21,
     "Private shortlist of under-21 talent in a 3-4-3."),
]


def main() -> int:
    s = settings()
    with psycopg.connect(s.pg_admin_db_dsn) as conn:
        users = dict(conn.execute("SELECT username::text, user_id FROM app_users"))
        for owner, name, formation, budget, per_club, public, bench, max_age, notes in SQUADS:
            uid = users[owner]
            if conn.execute("SELECT 1 FROM squads WHERE owner_id = %s AND name = %s", (uid, name)).fetchone():
                continue
            conn.execute("SELECT set_config('app.user_id', %s, true), set_config('app.role', 'manager', true)",
                         (str(uid),))
            sid = conn.execute("""INSERT INTO squads (owner_id, name, formation_id, budget_eur, max_per_club,
                                                      is_public, notes)
                                  VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING squad_id""",
                               (uid, name, formation, budget, per_club, public, notes)).fetchone()[0]
            n = conn.execute("SELECT auto_fill_squad(%s, %s, %s)", (sid, bench, max_age)).fetchone()[0]
            captain = conn.execute("""SELECT sp.slot_code FROM squad_players sp
                                      JOIN mv_player_ratings r USING (player_id)
                                      JOIN formation_slots fs USING (formation_id, slot_code)
                                      WHERE sp.squad_id = %s AND fs.is_starter
                                      ORDER BY r.rating DESC LIMIT 1""", (sid,)).fetchone()
            if captain:
                conn.execute("UPDATE squad_players SET is_captain = TRUE WHERE squad_id = %s AND slot_code = %s",
                             (sid, captain[0]))
            conn.commit()
            print(f"   squad '{name}' ({owner}): {n} players")
        # watchlist: the fastest risers aged <= 21 for the manager
        uid = users["manager"]
        conn.execute("""
            INSERT INTO watchlist (user_id, player_id, priority, note)
            SELECT %s, c.player_id, 1 + (row_number() OVER (ORDER BY m.eur_per_month DESC) - 1) / 3,
                   'Rising fast: +EUR ' || to_char(m.eur_per_month, 'FM999G999G999') || ' per month'
            FROM mv_value_momentum m JOIN v_player_card c USING (player_id)
            WHERE c.age <= 21 AND c.market_value_eur > 0
            ORDER BY m.eur_per_month DESC LIMIT 8
            ON CONFLICT DO NOTHING""", (uid,))
        conn.commit()
    print("[demo] squads and watchlist seeded")
    return 0


if __name__ == "__main__":
    sys.exit(main())
