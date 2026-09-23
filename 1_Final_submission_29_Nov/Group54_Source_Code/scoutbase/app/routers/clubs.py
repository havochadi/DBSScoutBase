"""Clubs: squad, finances (materialised view), hierarchy (recursive CTE), time machine (range types)."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, HTTPException, Query

from app.db import pg
from app.responses import ok

router = APIRouter(prefix="/api/clubs", tags=["clubs"])


@router.get("")
def list_clubs(q: str | None = Query(None, max_length=60), league: str | None = Query(None, max_length=12),
               limit: int = Query(40, le=200)):
    with pg() as db:
        rows = db.all("""
            SELECT c.club_id, c.name, c.league_id, l.name AS league, co.name AS country, c.logo_url,
                   count(p.player_id) FILTER (WHERE p.market_value_eur > 0)   AS squad_size,
                   coalesce(sum(p.market_value_eur), 0)                       AS squad_value_eur,
                   round(avg(age_at(p.date_of_birth)) FILTER (WHERE p.market_value_eur > 0), 1) AS avg_age
            FROM clubs c
            LEFT JOIN competitions l ON l.competition_id = c.league_id
            LEFT JOIN countries co ON co.country_id = c.country_id
            LEFT JOIN players p ON p.current_club_id = c.club_id
            WHERE NOT c.is_pseudo
              AND (%(q)s::text IS NULL OR lower(f_unaccent(c.name)) %%> lower(f_unaccent(%(q)s))
                   OR lower(f_unaccent(c.name)) LIKE '%%' || lower(f_unaccent(%(q)s)) || '%%')
              AND (%(league)s::text IS NULL OR c.league_id = %(league)s)
              AND (%(q)s::text IS NOT NULL OR %(league)s::text IS NOT NULL OR l.tier = 1)
            GROUP BY c.club_id, l.name, co.name
            HAVING %(q)s::text IS NOT NULL OR count(p.player_id) > 0
            ORDER BY squad_value_eur DESC
            LIMIT %(limit)s""", {"q": q, "league": league, "limit": limit}, label="clubs by squad value")
    return ok(rows)


@router.get("/{club_id}")
def club(club_id: int):
    with pg() as db:
        info = db.one("""
            SELECT c.*, l.name AS league, l.tier, co.name AS country FROM clubs c
            LEFT JOIN competitions l ON l.competition_id = c.league_id
            LEFT JOIN countries co ON co.country_id = c.country_id WHERE c.club_id = %s""", (club_id,),
                      label="club")
        if not info:
            raise HTTPException(404, "Club not found")
        squad = db.all("""
            SELECT c.player_id, c.name, c.position_group, c.position, c.age, c.nationality,
                   c.market_value_eur, c.rating, c.contract_expires, c.image_url,
                   rank() OVER (ORDER BY c.market_value_eur DESC NULLS LAST) AS value_rank,
                   round(100.0 * c.market_value_eur / nullif(sum(c.market_value_eur) OVER (), 0), 1) AS share_pct
            FROM v_player_card c
            WHERE c.current_club_id = %s AND c.market_value_eur > 0
            ORDER BY c.position_group, c.market_value_eur DESC""", (club_id,),
                       label="current squad with rank() and share of total (window functions)")
        finances = db.all("""
            SELECT season_start, spent_eur, received_eur, net_eur, arrivals, departures,
                   sum(net_eur) OVER (ORDER BY season_start) AS cumulative_net_eur
            FROM mv_club_finances WHERE club_id = %s AND NOT is_total AND season_start >= 2000
            ORDER BY season_start""", (club_id,), label="finances per season (materialised view + running sum)")
        totals = db.one("SELECT * FROM mv_club_finances WHERE club_id = %s AND is_total", (club_id,),
                        label="all-time totals (GROUPING SETS row)")
        family = db.all("SELECT * FROM club_family(%s) ORDER BY depth, name", (club_id,),
                        label="club family (recursive CTE with CYCLE clause)")
        history = db.all("""
            SELECT cs.season_start, co.name AS competition, co.tier, cs.rank, cs.matches, cs.wins, cs.draws,
                   cs.losses, cs.goals_for, cs.goals_against, cs.points, cs.manager_name
            FROM club_seasons cs JOIN competitions co USING (competition_id)
            WHERE cs.club_id = %s ORDER BY cs.season_start DESC LIMIT 30""", (club_id,), label="league history")
        top_moves = db.all("""
            (SELECT 'in' AS direction, player_id, player_name, from_club AS other_club, fee_eur, transfer_date
             FROM v_transfer_feed WHERE to_club_id = %(c)s AND fee_eur > 0 ORDER BY fee_eur DESC LIMIT 8)
            UNION ALL
            (SELECT 'out', player_id, player_name, to_club, fee_eur, transfer_date
             FROM v_transfer_feed WHERE from_club_id = %(c)s AND fee_eur > 0 ORDER BY fee_eur DESC LIMIT 8)
            """, {"c": club_id}, label="record signings and sales (UNION ALL)")
    return ok({"club": info, "squad": squad, "finances": finances, "totals": totals, "family": family,
               "history": history, "top_moves": top_moves})


@router.get("/{club_id}/squad-at")
def squad_at(club_id: int, on: date):
    """'Time machine': who was at the club on a given date (GiST index on a daterange)."""
    with pg() as db:
        rows = db.all("""
            SELECT p.player_id, p.name, p.position_group, p.position,
                   age_at(p.date_of_birth, %(d)s) AS age_then, s.via_kind,
                   lower(s.during) AS joined, upper(s.during) AS left_on,
                   (SELECT v.value_eur FROM market_valuations v WHERE v.player_id = p.player_id
                      AND v.valuation_date <= %(d)s ORDER BY v.valuation_date DESC LIMIT 1) AS value_then
            FROM player_club_spells s JOIN players p USING (player_id)
            -- ::int matters: psycopg sends 131 as smallint, and the btree_gist index on (club_id, during)
            -- has no int2/int4 cross-type operator, so without the cast the index is skipped (85 ms -> 2 ms)
            WHERE s.club_id = %(c)s::int AND s.during @> %(d)s::date
            ORDER BY value_then DESC NULLS LAST, p.name""", {"c": club_id, "d": on},
                      label="squad on date: during @> date (GiST range index) + value at that date")
    return ok(rows)
