-- =============================================================================
-- Scoutbase | 08 - AI fair-value model: feature engineering and predictions
--
-- The model (ml/train.py) learns what a player "should" cost from his profile and output
-- - age, position, playing time, goals and assists, international caps, contract, injuries,
-- the level of his league and club - WITHOUT seeing his own market value or anything derived
-- from it. Where the market price sits outside the model's 80% interval, the player is
-- flagged as under- or overvalued: a "Moneyball" signal for recruitment.
--
-- v_player_features is the single definition of the features: training reads all of it,
-- and the sync worker re-scores one player through the same view after an admin edit.
-- =============================================================================

CREATE OR REPLACE VIEW v_player_features WITH (security_invoker = true) AS
WITH params AS (
    SELECT data_as_of() AS as_of,
           -- season_start of the season in progress on the snapshot date (2025 = 2025/26)
           (CASE WHEN extract(month FROM data_as_of()) >= 7 THEN extract(year FROM data_as_of())
                 ELSE extract(year FROM data_as_of()) - 1 END)::int AS cur
),
-- playing record of the last three seasons, one row per player (conditional aggregation)
perf AS (
    SELECT s.player_id,
           sum(s.apps)                 FILTER (WHERE s.season_start = pr.cur - 1) AS apps_1,
           sum(s.apps - s.subbed_on)   FILTER (WHERE s.season_start = pr.cur - 1) AS starts_1,
           sum(s.minutes)              FILTER (WHERE s.season_start = pr.cur - 1) AS minutes_1,
           sum(s.goals)                FILTER (WHERE s.season_start = pr.cur - 1) AS goals_1,
           sum(s.assists)              FILTER (WHERE s.season_start = pr.cur - 1) AS assists_1,
           sum(s.clean_sheets)         FILTER (WHERE s.season_start = pr.cur - 1) AS clean_sheets_1,
           sum(s.apps)                 FILTER (WHERE s.season_start = pr.cur - 2) AS apps_2,
           sum(s.goals + s.assists)    FILTER (WHERE s.season_start = pr.cur - 2) AS ga_2,
           sum(s.apps)                 FILTER (WHERE s.season_start = pr.cur)     AS apps_0,
           sum(s.goals + s.assists)    FILTER (WHERE s.season_start = pr.cur)     AS ga_0,
           sum(s.apps)                 FILTER (WHERE c.kind = 'continental')      AS continental_apps,
           -- the best league level he actually played in last season (1 = top flight)
           min(c.tier)                 FILTER (WHERE c.kind = 'league' AND s.apps > 0
                                                 AND s.season_start = pr.cur - 1) AS played_tier_1
    FROM player_season_stats s
    JOIN competitions c USING (competition_id)
    CROSS JOIN params pr
    WHERE s.season_start BETWEEN pr.cur - 2 AND pr.cur
    GROUP BY s.player_id
),
intl AS (
    SELECT n.player_id,
           sum(n.caps)  FILTER (WHERE nt.is_senior)     AS senior_caps,
           sum(n.goals) FILTER (WHERE nt.is_senior)     AS senior_goals,
           max(n.caps)  FILTER (WHERE NOT nt.is_senior) AS youth_caps
    FROM national_team_careers n
    JOIN national_teams nt USING (national_team_id)
    GROUP BY n.player_id
),
-- context of the player's club and league: totals of the valued players, so each player's
-- OWN value can be left out below (leave-one-out) - the model must never see the target
club_ctx AS (
    SELECT current_club_id AS club_id, sum(market_value_eur)::numeric AS total, count(*) AS n
    FROM players WHERE market_value_eur > 0 AND date_of_death IS NULL
    GROUP BY current_club_id
),
league_ctx AS (
    SELECT c.league_id, sum(p.market_value_eur)::numeric AS total, count(*) AS n
    FROM players p JOIN clubs c ON c.club_id = p.current_club_id
    WHERE p.market_value_eur > 0 AND p.date_of_death IS NULL AND c.league_id IS NOT NULL
    GROUP BY c.league_id
)
SELECT p.player_id,
       p.position_group::text                                       AS position_group,
       coalesce(p.position, p.position_group::text)                 AS position,
       coalesce(p.foot::text, 'unknown')                            AS foot,
       c.league_id,                                                 -- not a feature: names the peer group in explanations
       round(((pr.as_of - p.date_of_birth) / 365.25)::numeric, 2)   AS age,
       p.height_cm,
       l.tier                                                       AS league_tier,
       (l.competition_id IN ('GB1', 'ES1', 'IT1', 'L1', 'FR1'))     AS big5_league,
       round(log(1 + (cc.total - coalesce(p.market_value_eur, 0))
                     / nullif(cc.n - (coalesce(p.market_value_eur, 0) > 0)::int, 0)), 4) AS club_level,
       round(log(1 + (lc.total - coalesce(p.market_value_eur, 0))
                     / nullif(lc.n - (coalesce(p.market_value_eur, 0) > 0)::int, 0)), 4) AS league_level,
       round(((p.contract_expires - pr.as_of) / 30.44)::numeric, 1) AS contract_months,
       round(((pr.as_of - p.joined_on) / 365.25)::numeric, 2)       AS years_at_club,
       (p.on_loan_from_club_id IS NOT NULL)                         AS on_loan,
       coalesce(f.apps_1, 0)            AS apps_1,
       coalesce(f.starts_1, 0)          AS starts_1,
       f.minutes_1,
       coalesce(f.goals_1, 0)           AS goals_1,
       coalesce(f.assists_1, 0)         AS assists_1,
       coalesce(f.clean_sheets_1, 0)    AS clean_sheets_1,
       coalesce(f.apps_2, 0)            AS apps_2,
       coalesce(f.ga_2, 0)              AS ga_2,
       coalesce(f.apps_0, 0)            AS apps_0,
       coalesce(f.ga_0, 0)              AS ga_0,
       coalesce(f.continental_apps, 0)  AS continental_apps,
       f.played_tier_1,
       coalesce(i.senior_caps, 0)       AS senior_caps,
       coalesce(i.senior_goals, 0)      AS senior_goals,
       coalesce(i.youth_caps, 0)        AS youth_caps,
       coalesce(ip.injuries_3y, 0)      AS injuries_3y,
       coalesce(ip.days_missed_3y, 0)   AS days_missed_3y,
       coalesce(ip.currently_injured, false) AS currently_injured,
       -- the label (NOT a feature) and whether it is recent enough to learn from
       p.market_value_eur,
       (p.market_value_eur > 0 AND p.market_value_date >= pr.as_of - INTERVAL '12 months') AS trainable
FROM players p
CROSS JOIN params pr
LEFT JOIN clubs c            ON c.club_id = p.current_club_id
LEFT JOIN competitions l     ON l.competition_id = c.league_id
LEFT JOIN club_ctx cc        ON cc.club_id = p.current_club_id
LEFT JOIN league_ctx lc      ON lc.league_id = c.league_id
LEFT JOIN perf f             ON f.player_id = p.player_id
LEFT JOIN intl i             ON i.player_id = p.player_id
LEFT JOIN v_injury_profile ip ON ip.player_id = p.player_id
WHERE p.date_of_death IS NULL
  AND p.date_of_birth IS NOT NULL
  AND p.position_group IS NOT NULL
  AND p.market_value_eur > 0;

-- --------------------------------------------------------------------------
-- Predictions. One row per valued player, written by ml/train.py (all players) and by the
-- sync worker (players an admin changed). For players the model was trained on, the stored
-- prediction is OUT-OF-FOLD (made by a model that never saw that player), so a player's own
-- price cannot pull "his" prediction towards itself.
-- --------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ai_valuations (
    player_id      INTEGER PRIMARY KEY REFERENCES players ON DELETE CASCADE,
    model_version  TEXT NOT NULL,                 -- _id of the model document in MongoDB ml_models
    predicted_eur  eur  NOT NULL,                 -- median estimate (fair value)
    low_eur        eur  NOT NULL,                 -- 10th percentile
    high_eur       eur  NOT NULL,                 -- 90th percentile
    out_of_fold    BOOLEAN NOT NULL,
    scored_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (low_eur <= predicted_eur AND predicted_eur <= high_eur)
);

-- Market price against the model. "undervalued" = the price is below the model's 80% interval.
CREATE OR REPLACE VIEW v_value_gap WITH (security_invoker = true) AS
SELECT a.player_id, p.market_value_eur, a.predicted_eur, a.low_eur, a.high_eur, a.model_version, a.scored_at,
       (a.predicted_eur - p.market_value_eur)                                   AS gap_eur,
       round(a.predicted_eur::numeric / nullif(p.market_value_eur, 0), 3)        AS fair_ratio,
       CASE WHEN p.market_value_eur < a.low_eur  THEN 'undervalued'
            WHEN p.market_value_eur > a.high_eur THEN 'overvalued'
            ELSE 'fair' END                                                      AS verdict
FROM ai_valuations a
JOIN players p USING (player_id)
WHERE p.market_value_eur > 0;
