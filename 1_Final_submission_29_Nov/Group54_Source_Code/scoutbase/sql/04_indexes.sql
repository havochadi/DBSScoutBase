-- =============================================================================
-- Scoutbase | 04 - secondary indexes (each one backs a concrete query in the app)
-- =============================================================================

-- players ---------------------------------------------------------------------
-- fuzzy, accent-insensitive search:  WHERE search_text % 'mbape'  /  ILIKE '%...%'
CREATE INDEX IF NOT EXISTS ix_players_search_trgm ON players USING gin (search_text gin_trgm_ops);
-- position filter + "most valuable first" ordering (index-ordered top-N scans)
CREATE INDEX IF NOT EXISTS ix_players_group_value ON players (position_group, market_value_eur DESC NULLS LAST);
-- partial index: only valued (active) players are ever ranked by value
CREATE INDEX IF NOT EXISTS ix_players_value_active ON players (market_value_eur DESC) WHERE market_value_eur > 0;
CREATE INDEX IF NOT EXISTS ix_players_club  ON players (current_club_id);
CREATE INDEX IF NOT EXISTS ix_players_agent ON players (agent_id);
CREATE INDEX IF NOT EXISTS ix_players_dob   ON players (date_of_birth);

-- clubs -----------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS ix_clubs_name_trgm ON clubs USING gin (lower(f_unaccent(name)) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS ix_clubs_league  ON clubs (league_id);
CREATE INDEX IF NOT EXISTS ix_clubs_country ON clubs (country_id);
CREATE INDEX IF NOT EXISTS ix_aff_child     ON club_affiliations (child_club_id);

-- transfers -------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS ix_tr_player_date ON transfers (player_id, transfer_date DESC);
CREATE INDEX IF NOT EXISTS ix_tr_to_season   ON transfers (to_club_id, season_start);
CREATE INDEX IF NOT EXISTS ix_tr_from_season ON transfers (from_club_id, season_start);
-- partial + covering: "biggest paid transfers of a season" never touches free transfers
CREATE INDEX IF NOT EXISTS ix_tr_paid ON transfers (season_start, fee_eur DESC)
    INCLUDE (player_id, from_club_id, to_club_id) WHERE fee_eur > 0;

-- "club time machine": who was at club X on date D  ->  WHERE club_id = X AND during @> D
CREATE INDEX IF NOT EXISTS ix_spells_club_during ON player_club_spells USING gist (club_id, during);

-- performance data ------------------------------------------------------------
CREATE INDEX IF NOT EXISTS ix_pss_club_season ON player_season_stats (club_id, season_start);
CREATE INDEX IF NOT EXISTS ix_pss_comp_season ON player_season_stats (competition_id, season_start);
CREATE INDEX IF NOT EXISTS ix_pss_season      ON player_season_stats (season_start);
CREATE INDEX IF NOT EXISTS ix_inj_player      ON injuries (player_id, from_date DESC);
CREATE INDEX IF NOT EXISTS ix_ntc_team        ON national_team_careers (national_team_id);
CREATE INDEX IF NOT EXISTS ix_cit_country     ON player_citizenships (country_id);
CREATE INDEX IF NOT EXISTS ix_cs_comp_season  ON club_seasons (competition_id, season_start, rank);
-- reverse direction of the teammate graph (edges are stored one way)
CREATE INDEX IF NOT EXISTS ix_tl_teammate     ON teammate_links (teammate_id);

-- application tables ----------------------------------------------------------
CREATE INDEX IF NOT EXISTS ix_squads_owner   ON squads (owner_id);
CREATE INDEX IF NOT EXISTS ix_sp_player      ON squad_players (player_id);
CREATE INDEX IF NOT EXISTS ix_wl_player      ON watchlist (player_id);
CREATE INDEX IF NOT EXISTS ix_audit_table_ts ON audit_log (table_name, changed_at DESC);
