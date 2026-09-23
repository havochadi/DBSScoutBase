-- =============================================================================
-- Scoutbase | 05 - views and materialised views
-- Views use security_invoker (PG15+) so row-level security is evaluated for the
-- *calling* role, not the view owner.
-- =============================================================================

-- --------------------------------------------------------------------------
-- Scoutbase Rating (SBR, 40-99): a FIFA-style overall rating computed in SQL.
--   * 49 pts  log-scaled market value (crowd-sourced quality signal)
--   * +/-3    recent form percentile within position group (window function)
--   * +2 / -2 league tier bonus
-- Materialised because it scans ~1.9M season rows; refreshed CONCURRENTLY.
-- --------------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS mv_player_ratings CASCADE;
CREATE MATERIALIZED VIEW mv_player_ratings AS
WITH params AS (
    SELECT (extract(year FROM data_as_of())::int - 1) AS from_season
),
recent AS (
    SELECT s.player_id,
           sum(s.apps)                                           AS apps,
           sum(s.minutes)                                        AS minutes,
           sum(s.goals)                                          AS goals,
           sum(s.assists)                                        AS assists,
           sum(s.clean_sheets)                                   AS clean_sheets,
           min(c.tier) FILTER (WHERE c.kind = 'league')          AS best_tier
    FROM player_season_stats s
    JOIN competitions c USING (competition_id)
    WHERE s.season_start >= (SELECT from_season FROM params)
    GROUP BY s.player_id
),
base AS (
    SELECT p.player_id, p.position_group, coalesce(p.position, p.position_group::text) AS pos_key,
           p.market_value_eur AS mv,
           r.apps, r.minutes, r.goals, r.assists, r.clean_sheets, r.best_tier,
           -- per-appearance rates: minutes are missing for ~62% of source rows, appearances never are
           CASE WHEN r.apps >= 8 THEN (r.goals + r.assists)::numeric / r.apps END AS ga_rate,
           CASE WHEN r.apps >= 5 THEN r.clean_sheets::numeric / r.apps END      AS cs_rate
    FROM players p
    LEFT JOIN recent r USING (player_id)
    WHERE p.market_value_eur > 0
      AND p.position_group IS NOT NULL
      AND p.date_of_death IS NULL
),
scored AS (
    SELECT b.*,
           greatest(0, least(1, (log(greatest(b.mv, 10000)::numeric) - 4) / (log(200000000::numeric) - 4))) AS value_score,
           CASE WHEN b.position_group IN ('Goalkeeper', 'Defender')
                THEN percent_rank() OVER (PARTITION BY b.position_group ORDER BY coalesce(b.cs_rate, 0))
                ELSE percent_rank() OVER (PARTITION BY b.position_group ORDER BY coalesce(b.ga_rate, 0))
           END AS form_pct,
           CASE b.best_tier WHEN 1 THEN 2 WHEN 2 THEN 0 ELSE -2 END AS tier_bonus
    FROM base b
)
SELECT player_id, position_group, pos_key, mv AS market_value_eur, apps, minutes, goals, assists, clean_sheets,
       round(ga_rate, 3)             AS ga_per_app,
       round(value_score, 4)         AS value_score,
       round(form_pct::numeric, 4)   AS form_pct,
       tier_bonus,
       least(99, greatest(40, round(44 + 49 * value_score + 6 * (form_pct - 0.5) + tier_bonus)))::smallint AS rating
FROM scored;
CREATE UNIQUE INDEX ux_mv_ratings_player ON mv_player_ratings (player_id);
CREATE INDEX ix_mv_ratings_group_rating ON mv_player_ratings (position_group, rating DESC);
CREATE INDEX ix_mv_ratings_pos_rating   ON mv_player_ratings (pos_key, rating DESC);

-- --------------------------------------------------------------------------
-- Player card: the one-stop "current snapshot" of a player (7-way join)
-- --------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_player_card WITH (security_invoker = true) AS
SELECT p.player_id, p.name, p.full_name, p.position_group, p.position,
       p.date_of_birth, age_at(p.date_of_birth) AS age, p.height_cm, p.foot,
       p.market_value_eur, p.market_value_date, p.peak_value_eur,
       p.current_club_id, c.name AS club_name, c.is_pseudo AS club_is_pseudo,
       c.league_id, l.name AS league_name, l.tier AS league_tier,
       pc.country_id AS nationality_id, co.name AS nationality,
       p.contract_expires, a.name AS agent_name, p.image_url, p.date_of_death,
       r.rating
FROM players p
LEFT JOIN clubs c                ON c.club_id = p.current_club_id
LEFT JOIN competitions l         ON l.competition_id = c.league_id
LEFT JOIN player_citizenships pc ON pc.player_id = p.player_id AND pc.is_primary
LEFT JOIN countries co           ON co.country_id = pc.country_id
LEFT JOIN agents a               ON a.agent_id = p.agent_id
LEFT JOIN mv_player_ratings r    ON r.player_id = p.player_id;

-- --------------------------------------------------------------------------
-- Transfer feed with derived metrics
-- --------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_transfer_feed WITH (security_invoker = true) AS
SELECT t.transfer_id, t.transfer_date, t.season_start, t.kind, t.fee_eur, t.market_value_eur,
       p.player_id, p.name AS player_name, p.position_group,
       age_at(p.date_of_birth, t.transfer_date) AS age_at_transfer,
       t.from_club_id, fc.name AS from_club, fc.league_id AS from_league,
       t.to_club_id,   tc.name AS to_club,   tc.league_id AS to_league,
       CASE WHEN t.market_value_eur > 0 AND t.fee_eur > 0
            THEN round(t.fee_eur::numeric / t.market_value_eur, 2) END AS fee_to_value
FROM transfers t
JOIN players p  ON p.player_id  = t.player_id
JOIN clubs  fc  ON fc.club_id   = t.from_club_id
JOIN clubs  tc  ON tc.club_id   = t.to_club_id;

-- --------------------------------------------------------------------------
-- Club finances per season + all-time totals in ONE pass (GROUPING SETS)
-- --------------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS mv_club_finances CASCADE;
CREATE MATERIALIZED VIEW mv_club_finances AS
WITH flows AS (
    SELECT to_club_id AS club_id, season_start, coalesce(fee_eur, 0) AS spent, 0::bigint AS received,
           1 AS arrivals, 0 AS departures
    FROM transfers WHERE kind <> 'Return from loan'
    UNION ALL
    SELECT from_club_id, season_start, 0, coalesce(fee_eur, 0), 0, 1
    FROM transfers WHERE kind <> 'Return from loan'
)
SELECT club_id,
       coalesce(season_start, 0)::smallint      AS season_key,     -- 0 = all-time total row
       season_start,
       sum(spent)::bigint                       AS spent_eur,
       sum(received)::bigint                    AS received_eur,
       (sum(received) - sum(spent))::bigint     AS net_eur,
       sum(arrivals)::int                       AS arrivals,
       sum(departures)::int                     AS departures,
       (GROUPING(season_start) = 1)             AS is_total
FROM flows
GROUP BY GROUPING SETS ((club_id, season_start), (club_id));
CREATE UNIQUE INDEX ux_mv_fin ON mv_club_finances (club_id, season_key);
CREATE INDEX ix_mv_fin_season ON mv_club_finances (season_key, spent_eur DESC);

-- --------------------------------------------------------------------------
-- Value momentum: least-squares slope of market value over the last 18 months
-- (regr_slope aggregate) - "whose price is rising fastest?"
-- --------------------------------------------------------------------------
DROP MATERIALIZED VIEW IF EXISTS mv_value_momentum CASCADE;
CREATE MATERIALIZED VIEW mv_value_momentum AS
SELECT v.player_id,
       count(*)::int AS points,
       round(regr_slope(v.value_eur, extract(epoch FROM v.valuation_date::timestamp) / 2629800.0)::numeric, 0) AS eur_per_month,
       round(regr_r2(v.value_eur, extract(epoch FROM v.valuation_date::timestamp))::numeric, 3)               AS r2,
       (array_agg(v.value_eur ORDER BY v.valuation_date ASC))[1]  AS first_value,
       (array_agg(v.value_eur ORDER BY v.valuation_date DESC))[1] AS last_value
FROM market_valuations v
WHERE v.valuation_date >= data_as_of() - INTERVAL '18 months'
GROUP BY v.player_id
HAVING count(*) >= 3;
CREATE UNIQUE INDEX ux_mv_momentum ON mv_value_momentum (player_id);
CREATE INDEX ix_mv_momentum_slope ON mv_value_momentum (eur_per_month DESC);

-- --------------------------------------------------------------------------
-- Squad overview (RLS on squads applies because of security_invoker)
-- --------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_squad_overview WITH (security_invoker = true) AS
SELECT s.squad_id, s.owner_id, u.username::text AS owner, u.display_name AS owner_name,
       s.name, s.formation_id, f.code AS formation, s.budget_eur, s.max_per_club,
       s.is_public, s.notes, s.version, s.created_at, s.updated_at,
       count(sp.player_id)::int                                        AS players,
       (count(sp.player_id) FILTER (WHERE fs.is_starter))::int         AS starters,
       coalesce(sum(p.market_value_eur), 0)::bigint                    AS squad_value_eur,
       (s.budget_eur - coalesce(sum(p.market_value_eur), 0))::bigint   AS remaining_eur,
       round(avg(age_at(p.date_of_birth)) FILTER (WHERE fs.is_starter), 1) AS avg_age_xi,
       round(avg(r.rating) FILTER (WHERE fs.is_starter), 1)            AS avg_rating_xi,
       count(DISTINCT p.current_club_id)::int                          AS distinct_clubs
FROM squads s
JOIN app_users  u ON u.user_id = s.owner_id
JOIN formations f ON f.formation_id = s.formation_id
LEFT JOIN squad_players   sp ON sp.squad_id = s.squad_id
LEFT JOIN formation_slots fs ON fs.formation_id = sp.formation_id AND fs.slot_code = sp.slot_code
LEFT JOIN players         p  ON p.player_id = sp.player_id
LEFT JOIN mv_player_ratings r ON r.player_id = sp.player_id
GROUP BY s.squad_id, u.username, u.display_name, f.code;

-- --------------------------------------------------------------------------
-- Injury profile: availability risk used by the squad builder
-- --------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_injury_profile WITH (security_invoker = true) AS
SELECT i.player_id,
       count(*)::int                                                           AS injuries_total,
       (count(*) FILTER (WHERE i.from_date >= data_as_of() - INTERVAL '3 years'))::int AS injuries_3y,
       coalesce(sum(i.days_missed) FILTER (WHERE i.from_date >= data_as_of() - INTERVAL '3 years'), 0)::int AS days_missed_3y,
       max(i.from_date)                                                        AS last_injury_date,
       bool_or(i.end_date >= data_as_of()
               OR (i.end_date IS NULL AND i.from_date >= data_as_of() - INTERVAL '90 days')) AS currently_injured
FROM injuries i
GROUP BY i.player_id;
