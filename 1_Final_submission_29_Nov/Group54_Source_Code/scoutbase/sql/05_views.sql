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
-- Club transfer spending per season + all-time totals in ONE pass (GROUPING SETS):
-- what the club has spent and raised, the context for a window's budget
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

-- (v_plan_overview is defined in 09_recruitment.sql: it calls plan_violations())

-- --------------------------------------------------------------------------
-- Club reconciliation: players whose profile club (players.current_club_id, a
-- snapshot as of data_as_of()) differs from the club of their latest recorded move
-- on or before that date, with the reason. Most differences are not errors - the
-- profile records statuses (retired, without club) that nobody "transfers" to.
-- load_postgres.reconcile_spells() acts on the categories:
--   retired / without club or unknown / unresolved conflict -> open spell flagged end_uncertain
--   unrecorded move (dated by profile)   -> spell inferred from the profile (source 'profile')
--   move dated after the snapshot, reserve or youth side -> consistent, left alone
-- --------------------------------------------------------------------------
CREATE OR REPLACE VIEW v_club_reconciliation WITH (security_invoker = true) AS
WITH last_move AS (
    SELECT DISTINCT ON (t.player_id) t.player_id, t.transfer_date, t.to_club_id
    FROM transfers t
    WHERE t.transfer_date <= data_as_of()
    ORDER BY t.player_id, t.transfer_date DESC, t.transfer_id DESC
)
SELECT p.player_id, p.name, p.current_club_id AS profile_club_id, pc.name AS profile_club,
       l.to_club_id AS last_move_club_id, lc.name AS last_move_club, l.transfer_date AS last_move_date,
       p.joined_on,
       CASE
           WHEN pc.is_pseudo AND pc.name ILIKE 'retired%' THEN 'retired'
           WHEN p.current_club_id IS NULL OR pc.is_pseudo THEN 'without club or unknown'
           WHEN EXISTS (SELECT 1 FROM transfers f
                        WHERE f.player_id = p.player_id AND f.transfer_date > data_as_of())
                THEN 'move dated after the snapshot'
           WHEN EXISTS (SELECT 1 FROM club_affiliations a
                        WHERE (a.parent_club_id, a.child_club_id) IN ((p.current_club_id, l.to_club_id),
                                                                      (l.to_club_id, p.current_club_id)))
                THEN 'reserve or youth side'
           WHEN p.joined_on > l.transfer_date AND p.joined_on <= data_as_of()
                THEN 'unrecorded move (dated by profile)'
           ELSE 'unresolved conflict'
       END AS category
FROM last_move l
JOIN players p ON p.player_id = l.player_id
LEFT JOIN clubs pc ON pc.club_id = p.current_club_id
LEFT JOIN clubs lc ON lc.club_id = l.to_club_id
WHERE p.current_club_id IS DISTINCT FROM l.to_club_id;

-- --------------------------------------------------------------------------
-- Injury profile: availability risk used by the squad audit, the target finder and the AI model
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
