"""Players: search, profiles, market value history, careers (PostgreSQL) + event data (MongoDB)."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query

from app.db import Principal, mongo, pg
from app.responses import ok
from app.security import optional_user

router = APIRouter(prefix="/api", tags=["players"])

SORTS = {  # whitelisted ORDER BY fragments (never interpolate user input into SQL)
    "value": "c.market_value_eur DESC NULLS LAST, c.player_id",
    "rating": "c.rating DESC NULLS LAST, c.market_value_eur DESC NULLS LAST",
    "age": "c.date_of_birth DESC NULLS LAST",
    "oldest": "c.date_of_birth ASC NULLS LAST",
    "name": "c.name ASC",
    "peak": "c.peak_value_eur DESC NULLS LAST",
    "relevance": "word_similarity(lower(f_unaccent(%(q)s)), p.search_text) DESC, c.market_value_eur DESC NULLS LAST",
}


@router.get("/search")
def quick_search(q: str = Query(min_length=2, max_length=60)):
    """Type-ahead across players and clubs. Word-level trigram similarity (%> operator, served by
    the GIN pg_trgm indexes) matches a typo against the best-matching word of a long name, so
    "mbape" finds "Kylian Mbappe" and "haland" finds "Erling Haaland"."""
    with pg() as db:
        players = db.all("""
            SELECT p.player_id, p.name, p.position, c.name AS club, p.market_value_eur,
                   round(word_similarity(lower(f_unaccent(%(q)s)), p.search_text)::numeric, 2) AS score
            FROM players p LEFT JOIN clubs c ON c.club_id = p.current_club_id
            WHERE p.search_text %%> lower(f_unaccent(%(q)s))
               OR p.search_text LIKE '%%' || lower(f_unaccent(%(q)s)) || '%%'
            ORDER BY (p.search_text LIKE lower(f_unaccent(%(q)s)) || '%%') DESC,
                     score DESC, p.market_value_eur DESC NULLS LAST
            LIMIT 8""", {"q": q}, label="fuzzy player search (pg_trgm word similarity)")
        clubs = db.all("""
            SELECT c.club_id, c.name, c.league_id FROM clubs c
            LEFT JOIN LATERAL (SELECT coalesce(sum(market_value_eur), 0) AS v FROM players
                               WHERE current_club_id = c.club_id) sv ON TRUE
            WHERE NOT c.is_pseudo AND (lower(f_unaccent(c.name)) %%> lower(f_unaccent(%(q)s))
                  OR lower(f_unaccent(c.name)) LIKE '%%' || lower(f_unaccent(%(q)s)) || '%%')
            -- relevance = text match + a small popularity prior (log of squad value)
            ORDER BY word_similarity(lower(f_unaccent(%(q)s)), lower(f_unaccent(c.name)))
                     + 0.05 * log(1 + sv.v) DESC
            LIMIT 5""", {"q": q}, label="fuzzy club search (pg_trgm word similarity + popularity prior)")
    return ok({"players": players, "clubs": clubs})


@router.get("/players")
def list_players(
    q: str | None = Query(None, max_length=60),
    position: Literal["Goalkeeper", "Defender", "Midfield", "Attack"] | None = None,
    detail: str | None = Query(None, max_length=40),
    league: str | None = Query(None, max_length=12),
    nationality: int | None = None,
    club: int | None = None,
    foot: Literal["left", "right", "both"] | None = None,
    min_age: int | None = Query(None, ge=15, le=45),
    max_age: int | None = Query(None, ge=15, le=45),
    min_value: int | None = Query(None, ge=0),
    max_value: int | None = Query(None, ge=0),
    active: bool = True,
    sort: Literal["value", "rating", "age", "oldest", "name", "peak", "relevance"] = "value",
    page: int = Query(1, ge=1, le=2000),
    page_size: int = Query(25, ge=5, le=100),
):
    params = {"q": q, "position": position, "detail": detail, "league": league, "nationality": nationality,
              "club": club, "foot": foot, "min_age": min_age, "max_age": max_age, "min_value": min_value,
              "max_value": max_value, "active": active, "limit": page_size, "offset": (page - 1) * page_size}
    order = SORTS["relevance"] if (sort == "relevance" and q) else SORTS.get(sort, SORTS["value"])
    sql = f"""
        SELECT c.player_id, c.name, c.position_group, c.position, c.age, c.date_of_birth, c.foot, c.height_cm,
               c.market_value_eur, c.peak_value_eur, c.current_club_id, c.club_name, c.league_id, c.league_name,
               c.nationality, c.nationality_id, c.rating, c.contract_expires, c.image_url,
               count(*) OVER () AS total
        FROM v_player_card c
        JOIN players p ON p.player_id = c.player_id
        WHERE (%(q)s::text IS NULL OR p.search_text %%> lower(f_unaccent(%(q)s))
               OR p.search_text LIKE '%%' || lower(f_unaccent(%(q)s)) || '%%')
          AND (%(position)s::text IS NULL OR c.position_group = %(position)s::position_group)
          AND (%(detail)s::text IS NULL OR c.position = %(detail)s)
          AND (%(league)s::text IS NULL OR c.league_id = %(league)s)
          AND (%(nationality)s::int IS NULL OR EXISTS (SELECT 1 FROM player_citizenships pc
               WHERE pc.player_id = c.player_id AND pc.country_id = %(nationality)s))
          AND (%(club)s::int IS NULL OR c.current_club_id = %(club)s)
          AND (%(foot)s::text IS NULL OR c.foot = %(foot)s::foot_type)
          AND (%(min_age)s::int IS NULL OR c.age >= %(min_age)s)
          AND (%(max_age)s::int IS NULL OR c.age <= %(max_age)s)
          AND (%(min_value)s::bigint IS NULL OR c.market_value_eur >= %(min_value)s)
          AND (%(max_value)s::bigint IS NULL OR c.market_value_eur <= %(max_value)s)
          AND (NOT %(active)s OR (c.market_value_eur > 0 AND c.date_of_death IS NULL))
        ORDER BY {order}
        LIMIT %(limit)s OFFSET %(offset)s"""
    with pg() as db:
        rows = db.all(sql, params, label="player search (view + filters + window count)")
    total = rows[0]["total"] if rows else 0
    for r in rows:
        r.pop("total", None)
    return ok(rows, page=page, page_size=page_size, total=total)


@router.get("/players/filters")
def filter_options():
    with pg() as db:
        leagues = db.all("""
            SELECT l.competition_id, l.name, co.name AS country, l.tier, count(*) AS players
            FROM players p JOIN clubs c ON c.club_id = p.current_club_id
            JOIN competitions l ON l.competition_id = c.league_id
            LEFT JOIN countries co ON co.country_id = l.country_id
            WHERE p.market_value_eur > 0 AND l.tier = 1
            GROUP BY l.competition_id, l.name, co.name, l.tier
            HAVING count(*) >= 150
            ORDER BY sum(p.market_value_eur) DESC LIMIT 40""", label="leagues by total squad value")
        nations = db.all("""
            SELECT co.country_id, co.name, count(*) AS players
            FROM player_citizenships pc JOIN countries co USING (country_id)
            JOIN players p USING (player_id)
            WHERE pc.is_primary AND p.market_value_eur > 0
            GROUP BY co.country_id, co.name ORDER BY co.name""", label="nationalities")
        positions = db.all("""
            SELECT position_group, position, count(*) AS players FROM players
            WHERE market_value_eur > 0 AND position IS NOT NULL
            GROUP BY position_group, position ORDER BY position_group, count(*) DESC""", label="positions")
    return ok({"leagues": leagues, "nationalities": nations, "positions": positions})


@router.get("/players/compare")
def compare(ids: str = Query(pattern=r"^\d+(,\d+){1,3}$")):
    id_list = [int(x) for x in ids.split(",")]
    with pg() as db:
        cards = db.all("""
            SELECT c.*, r.value_score, r.form_pct, r.ga_per_app, r.minutes AS recent_minutes,
                   r.goals AS recent_goals, r.assists AS recent_assists,
                   ip.injuries_3y, ip.days_missed_3y,
                   (SELECT coalesce(sum(caps), 0) FROM national_team_careers n
                    JOIN national_teams nt USING (national_team_id)
                    WHERE n.player_id = c.player_id AND nt.is_senior) AS caps,
                   l.sb_player_id
            FROM v_player_card c
            LEFT JOIN mv_player_ratings r ON r.player_id = c.player_id
            LEFT JOIN LATERAL (SELECT * FROM v_injury_profile v WHERE v.player_id = c.player_id OFFSET 0) ip ON TRUE
            LEFT JOIN sb_player_links l ON l.player_id = c.player_id
            WHERE c.player_id = ANY(%s)""", (id_list,), label="comparison cards")
    profiles = {p["tm_id"]: p for p in mongo().find(
        "player_profiles", {"tm_id": {"$in": id_list}},
        {"per90": 1, "pct": 1, "tm_id": 1, "minutes": 1, "style": 1, "group": 1}, label="event-data profiles")}
    for c in cards:
        c["events"] = profiles.get(c["player_id"])
    cards.sort(key=lambda c: id_list.index(c["player_id"]))
    return ok(cards)


@router.get("/players/{player_id}")
def player_profile(player_id: int, user: Principal = Depends(optional_user)):
    with pg(user) as db:
        card = db.one("SELECT * FROM v_player_card WHERE player_id = %s", (player_id,), label="player card (view)")
        if not card:
            raise HTTPException(404, "Player not found")
        extra = db.one("""
            SELECT p.full_name, p.place_of_birth, bc.name AS birth_country, p.joined_on, p.outfitter,
                   p.is_eu, lc.name AS on_loan_from, p.on_loan_from_club_id,
                   r.value_score, r.form_pct, r.tier_bonus, r.ga_per_app, r.minutes AS recent_minutes,
                   r.goals AS recent_goals, r.assists AS recent_assists, r.apps AS recent_apps,
                   m.eur_per_month, m.first_value, m.last_value, m.r2,
                   ip.injuries_total, ip.injuries_3y, ip.days_missed_3y, ip.last_injury_date, ip.currently_injured,
                   (SELECT count(*) + 1 FROM players x WHERE x.position_group = p.position_group
                      AND x.market_value_eur > p.market_value_eur) AS value_rank_in_group,
                   l.sb_player_id, l.confidence AS sb_link_confidence,
                   EXISTS (SELECT 1 FROM watchlist w WHERE w.player_id = p.player_id
                           AND w.user_id = app_user_id()) AS on_watchlist
            FROM players p
            LEFT JOIN countries bc ON bc.country_id = p.birth_country_id
            LEFT JOIN clubs lc ON lc.club_id = p.on_loan_from_club_id
            LEFT JOIN mv_player_ratings r ON r.player_id = p.player_id
            LEFT JOIN mv_value_momentum m ON m.player_id = p.player_id
            LEFT JOIN v_injury_profile ip ON ip.player_id = p.player_id
            LEFT JOIN sb_player_links l ON l.player_id = p.player_id
            WHERE p.player_id = %s""", (player_id,), label="profile extras (ratings MV, momentum MV, injuries view)")
        citizenships = db.all("""
            SELECT co.country_id, co.name, pc.is_primary FROM player_citizenships pc
            JOIN countries co USING (country_id) WHERE pc.player_id = %s ORDER BY pc.is_primary DESC""",
                              (player_id,), label="citizenships (M:N)")
        national = db.all("""
            SELECT nt.label, nt.is_senior, n.caps, n.goals, n.shirt_number, n.career_state
            FROM national_team_careers n JOIN national_teams nt USING (national_team_id)
            WHERE n.player_id = %s ORDER BY nt.is_senior DESC, n.caps DESC""", (player_id,),
                          label="national team careers")
    card.update(extra or {})
    card["citizenships"] = citizenships
    card["national_teams"] = national
    return ok(card)


@router.get("/players/{player_id}/values")
def market_values(player_id: int):
    with pg() as db:
        values = db.all("""
            SELECT valuation_date, value_eur,
                   value_eur - lag(value_eur) OVER w                                        AS change_eur,
                   round(100.0 * (value_eur - lag(value_eur) OVER w)
                         / nullif(lag(value_eur) OVER w, 0), 1)                              AS change_pct,
                   max(value_eur) OVER (w ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running_peak
            FROM market_valuations
            WHERE player_id = %s
            WINDOW w AS (ORDER BY valuation_date)
            ORDER BY valuation_date""", (player_id,), label="value history with LAG() / running peak")
        moves = db.all("""
            SELECT t.transfer_date, t.kind, t.fee_eur, fc.name AS from_club, tc.name AS to_club
            FROM transfers t JOIN clubs fc ON fc.club_id = t.from_club_id JOIN clubs tc ON tc.club_id = t.to_club_id
            WHERE t.player_id = %s AND t.transfer_date >= (SELECT min(valuation_date) FROM market_valuations
                                                           WHERE player_id = %s)
            ORDER BY t.transfer_date""", (player_id, player_id), label="transfers overlaid on value chart")
    return ok({"values": values, "transfers": moves})


@router.get("/players/{player_id}/transfers")
def transfers(player_id: int):
    with pg() as db:
        rows = db.all("""
            SELECT transfer_id, transfer_date, season_start, kind, fee_eur, market_value_eur, fee_to_value,
                   from_club_id, from_club, to_club_id, to_club, age_at_transfer
            FROM v_transfer_feed WHERE player_id = %s ORDER BY transfer_date DESC""", (player_id,),
                      label="transfer history (view)")
    return ok(rows)


@router.get("/players/{player_id}/career")
def career(player_id: int):
    with pg() as db:
        rows = db.all("""
            SELECT s.season_start, s.club_id, cl.name AS club, s.competition_id, co.name AS competition, co.kind,
                   s.apps, s.goals, s.assists, s.minutes, s.yellow_cards, s.red_cards, s.clean_sheets,
                   s.goals_conceded
            FROM player_season_stats s
            JOIN clubs cl ON cl.club_id = s.club_id
            JOIN competitions co ON co.competition_id = s.competition_id
            WHERE s.player_id = %s AND s.apps > 0
            ORDER BY s.season_start DESC, co.kind, s.apps DESC""", (player_id,), label="season-by-season stats")
        totals = db.all("""
            SELECT s.season_start, co.kind, sum(s.apps)::int AS apps, sum(s.goals)::int AS goals,
                   sum(s.assists)::int AS assists, sum(s.minutes)::int AS minutes,
                   GROUPING(s.season_start, co.kind) AS grouping_level
            FROM player_season_stats s JOIN competitions co USING (competition_id)
            WHERE s.player_id = %s
            GROUP BY ROLLUP (s.season_start, co.kind)
            ORDER BY s.season_start DESC NULLS LAST, co.kind NULLS LAST""", (player_id,),
                        label="career totals with GROUP BY ROLLUP")
    return ok({"seasons": rows, "totals": totals})


@router.get("/players/{player_id}/injuries")
def injuries(player_id: int):
    with pg() as db:
        rows = db.all("""
            SELECT injury, season_start, from_date, end_date, days_missed, games_missed
            FROM injuries WHERE player_id = %s ORDER BY from_date DESC""", (player_id,), label="injury history")
        by_type = db.all("""
            SELECT injury, count(*) AS times, sum(days_missed)::int AS days
            FROM injuries WHERE player_id = %s GROUP BY injury ORDER BY days DESC NULLS LAST LIMIT 8""",
                         (player_id,), label="injuries by type")
    return ok({"injuries": rows, "by_type": by_type})


@router.get("/players/{player_id}/teammates")
def teammates(player_id: int, limit: int = Query(15, le=50)):
    with pg() as db:
        rows = db.all("""
            WITH links AS (
                SELECT teammate_id AS mate, ppg, joint_goal_participation, minutes_together
                FROM teammate_links WHERE player_id = %(p)s
                UNION ALL
                SELECT player_id, ppg, joint_goal_participation, minutes_together
                FROM teammate_links WHERE teammate_id = %(p)s
            )
            SELECT DISTINCT ON (l.mate) l.mate AS player_id, pl.name, pl.position, c.name AS club,
                   l.ppg, l.joint_goal_participation, l.minutes_together, pl.market_value_eur
            FROM links l JOIN players pl ON pl.player_id = l.mate
            LEFT JOIN clubs c ON c.club_id = pl.current_club_id
            ORDER BY l.mate, l.minutes_together DESC NULLS LAST""", {"p": player_id},
                      label="teammates (self-referencing M:N, both directions)")
    rows.sort(key=lambda r: (-(r["joint_goal_participation"] or 0), -(r["minutes_together"] or 0)))
    return ok(rows[:limit])


@router.get("/players/{player_id}/events")
def event_profile(player_id: int):
    """StatsBomb event-data profile from MongoDB (only for linked players)."""
    m = mongo()
    prof = m.one("player_profiles", {"tm_id": player_id}, label="event profile (by tm_id)")
    if not prof:
        return ok(None)
    shots = m.find("events", {"player.tm_id": player_id, "type": "Shot", "period": {"$lt": 5}},
                   {"loc": 1, "end_loc": 1, "xg": 1, "outcome": 1, "match_id": 1, "minute": 1,
                    "shot.body_part": 1, "shot.type": 1, "penalty": 1},
                   label="shot map (index player.tm_id + type)")
    games = m.find("player_match_stats", {"player.tm_id": player_id},
                   {"match_id": 1, "date": 1, "opponent": 1, "competition": 1, "minutes": 1, "position": 1,
                    "stats.goals": 1, "stats.assists": 1, "stats.xg": 1, "stats.xa": 1, "stats.passes": 1,
                    "stats.key_passes": 1, "stats.progressive_passes": 1, "stats.pressures": 1},
                   sort=[("date", -1)], label="match log")
    return ok({"profile": prof, "shots": shots, "matches": games})
