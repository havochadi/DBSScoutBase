"""Transfer-market analytics - the showcase for aggregate, window and ordered-set SQL."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query

from app.db import pg
from app.responses import ok

router = APIRouter(prefix="/api/market", tags=["market"])
BIG5 = ["GB1", "ES1", "IT1", "L1", "FR1"]


@router.get("/seasons")
def seasons():
    with pg() as db:
        rows = db.all("""SELECT season_start, count(*) AS paid_transfers, sum(fee_eur) AS total_fees
                         FROM transfers WHERE fee_eur > 0 AND season_start BETWEEN 2000 AND 2025
                         GROUP BY season_start ORDER BY season_start""", label="fee volume per season")
    return ok(rows)


@router.get("/overview")
def overview(season: int = Query(2024, ge=1990, le=2026)):
    with pg() as db:
        kpis = db.one("""
            SELECT count(*) FILTER (WHERE fee_eur > 0)                         AS paid_transfers,
                   count(*) FILTER (WHERE kind = 'Loan')                        AS loans,
                   coalesce(sum(fee_eur), 0)                                    AS total_fees,
                   round(avg(fee_eur) FILTER (WHERE fee_eur > 0))               AS avg_fee,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY fee_eur)
                       FILTER (WHERE fee_eur > 0)                               AS median_fee,
                   max(fee_eur)                                                 AS record_fee
            FROM transfers WHERE season_start = %s""", (season,),
                      label="season KPIs (FILTER clause + percentile_cont ordered-set aggregate)")
        top = db.all("""
            SELECT t.transfer_id, t.transfer_date, t.fee_eur, t.market_value_eur, p.player_id, p.name AS player,
                   p.position, fc.name AS from_club, t.from_club_id, tc.name AS to_club, t.to_club_id,
                   round(t.fee_eur::numeric / nullif(t.market_value_eur, 0), 2) AS fee_to_value
            FROM transfers t
            JOIN players p ON p.player_id = t.player_id
            JOIN clubs fc ON fc.club_id = t.from_club_id
            JOIN clubs tc ON tc.club_id = t.to_club_id
            WHERE t.season_start = %s AND t.fee_eur > 0
            ORDER BY t.fee_eur DESC LIMIT 15""", (season,), label="biggest deals (partial covering index)")
        by_league = db.all("""
            SELECT l.competition_id, l.name AS league,
                   sum(f.spent_eur) AS spent, sum(f.received_eur) AS received, sum(f.net_eur) AS net
            FROM mv_club_finances f JOIN clubs c USING (club_id)
            JOIN competitions l ON l.competition_id = c.league_id
            WHERE f.season_key = %s AND l.tier = 1
            GROUP BY l.competition_id, l.name
            ORDER BY spent DESC LIMIT 10""", (season,), label="league spending (materialised view)")
    return ok({"kpis": kpis, "top_transfers": top, "leagues": by_league, "season": season})


@router.get("/spenders")
def spenders(season: int | None = Query(2024, ge=1990, le=2026),
             order: Literal["spent", "received", "net_spend", "net_income"] = "spent",
             limit: int = Query(20, le=100)):
    order_sql = {"spent": "f.spent_eur DESC", "received": "f.received_eur DESC",
                 "net_spend": "f.net_eur ASC", "net_income": "f.net_eur DESC"}[order]
    with pg() as db:
        rows = db.all(f"""
            SELECT f.club_id, c.name AS club, l.name AS league, f.spent_eur, f.received_eur, f.net_eur,
                   f.arrivals, f.departures,
                   rank() OVER (ORDER BY {order_sql}) AS rank
            FROM mv_club_finances f JOIN clubs c USING (club_id)
            LEFT JOIN competitions l ON l.competition_id = c.league_id
            WHERE f.season_key = coalesce(%(s)s, 0) AND NOT c.is_pseudo
            ORDER BY {order_sql} LIMIT %(n)s""", {"s": season, "n": limit},
                      label="club spending leaderboard (MV + rank())")
    return ok(rows)


@router.get("/flows")
def league_flows(season_from: int = Query(2020, ge=1995, le=2026), season_to: int = Query(2025, ge=1995, le=2026)):
    """Money flowing between the big-five leagues (and 'Other')."""
    with pg() as db:
        rows = db.all("""
            WITH t AS (
                SELECT CASE WHEN fc.league_id = ANY(%(big5)s) THEN fc.league_id ELSE 'Other' END AS from_league,
                       CASE WHEN tc.league_id = ANY(%(big5)s) THEN tc.league_id ELSE 'Other' END AS to_league,
                       tr.fee_eur
                FROM transfers tr
                JOIN clubs fc ON fc.club_id = tr.from_club_id
                JOIN clubs tc ON tc.club_id = tr.to_club_id
                WHERE tr.fee_eur > 0 AND tr.season_start BETWEEN %(a)s AND %(b)s
            )
            SELECT from_league, to_league, count(*) AS deals, sum(fee_eur) AS total_eur
            FROM t GROUP BY CUBE (from_league, to_league)
            ORDER BY from_league NULLS LAST, to_league NULLS LAST""",
                      {"big5": BIG5, "a": season_from, "b": season_to},
                      label="league-to-league money matrix with GROUP BY CUBE (row/column totals)")
    return ok({"flows": rows, "leagues": BIG5 + ["Other"]})


@router.get("/age-curve")
def age_curve():
    with pg() as db:
        rows = db.all("""
            SELECT position_group, age,
                   count(*)                                                          AS players,
                   round(avg(market_value_eur))                                      AS avg_value,
                   percentile_cont(0.5) WITHIN GROUP (ORDER BY market_value_eur)    AS median_value,
                   percentile_cont(0.9) WITHIN GROUP (ORDER BY market_value_eur)    AS p90_value
            FROM v_player_card
            WHERE market_value_eur > 0 AND age BETWEEN 16 AND 38 AND position_group IS NOT NULL
            GROUP BY position_group, age ORDER BY position_group, age""",
                      label="value by age and position (ordered-set aggregates)")
    return ok(rows)


@router.get("/momentum")
def momentum(direction: Literal["up", "down"] = "up", limit: int = Query(20, le=100)):
    with pg() as db:
        rows = db.all(f"""
            SELECT c.player_id, c.name, c.age, c.position, c.club_name, c.market_value_eur, c.rating,
                   m.eur_per_month, m.first_value, m.last_value, m.points, m.r2
            FROM mv_value_momentum m JOIN v_player_card c USING (player_id)
            WHERE c.market_value_eur > 0
            ORDER BY m.eur_per_month {"DESC" if direction == "up" else "ASC"} LIMIT %s""", (limit,),
                      label="value momentum (regr_slope materialised view)")
    return ok(rows)


@router.get("/deals")
def deals(kind: Literal["bargains", "overpays"] = "bargains", since: int = Query(2019, ge=2000, le=2026),
          limit: int = Query(20, le=100)):
    """Fee vs. market value at the time: the most over- and under-priced transfers."""
    cond = "fee_to_value <= 0.6" if kind == "bargains" else "fee_to_value >= 1.8"
    order = "fee_to_value ASC" if kind == "bargains" else "fee_to_value DESC"
    with pg() as db:
        rows = db.all(f"""
            SELECT * FROM (
                SELECT f.*, (SELECT p.market_value_eur FROM players p WHERE p.player_id = f.player_id) AS value_now
                FROM v_transfer_feed f
                WHERE f.season_start >= %s AND f.fee_eur >= 10000000 AND f.kind = 'Transfer'
            ) x WHERE {cond} ORDER BY {order} LIMIT %s""", (since, limit),
                      label="bargains/overpays (view + correlated sub-query)")
    return ok(rows)


@router.get("/roi")
def roi(since: int = Query(2019, ge=2000, le=2026), limit: int = Query(20, le=100)):
    """Best investments: value gained since the transfer (LATERAL join to the latest valuation)."""
    with pg() as db:
        rows = db.all("""
            SELECT t.transfer_id, t.transfer_date, p.player_id, p.name AS player, tc.name AS to_club,
                   t.fee_eur, v.value_eur AS value_now, v.valuation_date,
                   v.value_eur - t.fee_eur AS gain_eur,
                   round(100.0 * (v.value_eur - t.fee_eur) / t.fee_eur, 1) AS gain_pct
            FROM transfers t
            JOIN players p ON p.player_id = t.player_id AND p.current_club_id = t.to_club_id
            JOIN clubs tc ON tc.club_id = t.to_club_id
            CROSS JOIN LATERAL (
                SELECT value_eur, valuation_date FROM market_valuations mv
                WHERE mv.player_id = t.player_id ORDER BY valuation_date DESC LIMIT 1) v
            WHERE t.fee_eur >= 5000000 AND t.season_start >= %s AND t.kind = 'Transfer'
            ORDER BY gain_eur DESC LIMIT %s""", (since, limit), label="transfer ROI (LATERAL top-1 per row)")
    return ok(rows)


@router.get("/agents")
def agents(limit: int = Query(20, le=100)):
    with pg() as db:
        rows = db.all("""
            WITH ranked AS (
                SELECT a.agent_id, a.name AS agent, p.player_id, p.name AS player, p.market_value_eur,
                       row_number() OVER (PARTITION BY a.agent_id ORDER BY p.market_value_eur DESC) AS rn
                FROM agents a JOIN players p ON p.agent_id = a.agent_id
                WHERE p.market_value_eur > 0
            )
            SELECT agent_id, agent, count(*) AS clients, sum(market_value_eur) AS portfolio_eur,
                   max(player) FILTER (WHERE rn = 1) AS top_client,
                   max(market_value_eur) AS top_client_value
            FROM ranked GROUP BY agent_id, agent
            ORDER BY portfolio_eur DESC LIMIT %s""", (limit,),
                      label="agent portfolios (row_number() + FILTER)")
    return ok(rows)


@router.get("/dream-xi")
def dream_xi(formation_id: int = Query(1, ge=1, le=20), max_age: int | None = Query(None, ge=16, le=40)):
    """Best-rated natural fit for every slot of a formation, in ONE query: for each role, a LATERAL
    top-N per eligible position (index on (pos_key, rating DESC)), merged and numbered per role, then
    matched to the role's slots by position in an array; player cards are fetched only for the winners."""
    with pg() as db:
        rows = db.all("""
            WITH need AS (
                SELECT role_code, array_agg(slot_code ORDER BY sort_order) AS slots,
                       array_agg(x ORDER BY sort_order) AS xs, array_agg(y ORDER BY sort_order) AS ys
                FROM formation_slots WHERE formation_id = %(f)s AND is_starter GROUP BY role_code
            ), ranked AS (
                SELECT n.role_code, t.player_id,
                       row_number() OVER (PARTITION BY n.role_code
                                          ORDER BY t.rating DESC, t.market_value_eur DESC, t.player_id) AS rn
                FROM need n
                CROSS JOIN LATERAL (
                    SELECT best.player_id, best.rating, best.market_value_eur
                    FROM position_fit pf
                    CROSS JOIN LATERAL (
                        SELECT r.player_id, r.rating, r.market_value_eur
                        FROM mv_player_ratings r JOIN players p ON p.player_id = r.player_id
                        WHERE r.pos_key = pf.position
                          AND (%(age)s::int IS NULL OR p.date_of_birth > data_as_of() - make_interval(years => %(age)s + 1))
                        ORDER BY r.rating DESC, r.market_value_eur DESC, r.player_id
                        LIMIT cardinality(n.slots)) best
                    WHERE pf.role_code = n.role_code     -- natural positions: the best fit this role allows
                      AND pf.fit = (SELECT max(f2.fit) FROM position_fit f2 WHERE f2.role_code = n.role_code)
                    ORDER BY best.rating DESC, best.market_value_eur DESC, best.player_id
                    LIMIT cardinality(n.slots)) t
            )
            SELECT n.slots[rk.rn] AS slot_code, n.xs[rk.rn] AS x, n.ys[rk.rn] AS y, rk.role_code,
                   c.player_id, c.name, c.club_name, c.market_value_eur, c.rating, c.age, c.nationality, c.position
            FROM ranked rk JOIN need n USING (role_code)
            -- OFFSET 0 keeps the lookup per winner (index scans) instead of building all 92k cards
            CROSS JOIN LATERAL (SELECT * FROM v_player_card v WHERE v.player_id = rk.player_id OFFSET 0) c
            WHERE rk.rn <= cardinality(n.slots)
            ORDER BY n.ys[rk.rn], n.xs[rk.rn]""", {"f": formation_id, "age": max_age},
                      label="dream XI: LATERAL top-N per role + array indexing")
    return ok(rows)


@router.get("/expiring")
def expiring(months: int = Query(12, ge=1, le=36), limit: int = Query(25, le=100)):
    with pg() as db:
        rows = db.all("""
            SELECT c.player_id, c.name, c.age, c.position, c.club_name, c.league_name, c.market_value_eur,
                   c.rating, c.contract_expires
            FROM v_player_card c
            WHERE c.contract_expires BETWEEN data_as_of() AND data_as_of() + make_interval(months => %s)
              AND c.market_value_eur > 0
            ORDER BY c.market_value_eur DESC LIMIT %s""", (months, limit),
                      label="contracts expiring soon (free-agent targets)")
    return ok(rows)
