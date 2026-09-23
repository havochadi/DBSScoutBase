-- =============================================================================
-- Scoutbase | 09 - least-privilege roles, column privileges and row-level security
-- Roles themselves are created by etl/load_postgres.py (passwords come from .env):
--   scoutbase_app       LOGIN  - used by the FastAPI backend
--   scoutbase_readonly  group  - SELECT-only analytics access
--   scoutbase_analyst   LOGIN  - member of scoutbase_readonly (e.g. for BI tools)
--
-- Trust boundary: the policies below read the caller's identity from app_user_id() and
-- app_role(), which the backend sets per transaction with set_config() after verifying
-- the user's JWT. PostgreSQL cannot verify that identity itself - anyone holding the
-- scoutbase_app password can claim any user or role. RLS therefore enforces per-user
-- rules against bugs in the API code (a query that forgets a WHERE owner = ...), not
-- against a compromised backend credential; that credential must be protected like a
-- superuser secret for the application's data.
-- =============================================================================

REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO scoutbase_app, scoutbase_readonly;

-- ------------------------------------------------------------ read access
GRANT SELECT ON countries, competitions, clubs, club_affiliations, agents, players,
                player_citizenships, market_valuations, transfers, player_club_spells,
                player_season_stats, injuries, national_teams, national_team_careers,
                teammate_links, club_seasons, sb_player_links, sb_team_links,
                formations, slot_roles, position_fit, formation_slots, formation_links,
                app_settings,
                v_player_card, v_transfer_feed, v_injury_profile,
                mv_player_ratings, mv_club_finances, mv_value_momentum
      TO scoutbase_app, scoutbase_readonly;

-- the application may read user profiles but NEVER the password hash column
GRANT SELECT (user_id, username, display_name, role, favourite_club_id, created_at, last_login_at)
      ON app_users TO scoutbase_app;
GRANT UPDATE (display_name, favourite_club_id) ON app_users TO scoutbase_app;

-- ------------------------------------------------------------ write access
GRANT SELECT, INSERT, UPDATE, DELETE ON squads, squad_players, watchlist TO scoutbase_app;
GRANT SELECT ON v_squad_overview TO scoutbase_app;
-- reference data is writable by the app role, but RLS below restricts it to admins
GRANT INSERT, UPDATE, DELETE ON players, clubs, transfers, market_valuations, player_club_spells,
                                player_citizenships, sb_player_links TO scoutbase_app;
GRANT SELECT ON audit_log TO scoutbase_app;          -- no INSERT/UPDATE/DELETE: tamper-proof
-- outbox: the API queues activity entries; the sync worker (same login) marks rows delivered
GRANT SELECT, INSERT, UPDATE, DELETE ON sync_outbox TO scoutbase_app;
GRANT SELECT, INSERT, UPDATE ON idempotency_keys TO scoutbase_app;
GRANT SELECT ON v_club_reconciliation TO scoutbase_app, scoutbase_readonly;
GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO scoutbase_app;

-- SECURITY DEFINER functions: callable only by the application role
REVOKE ALL ON FUNCTION register_user(text, text, text, user_role), authenticate(text, text),
                       set_user_role(integer, user_role) FROM PUBLIC;
REVOKE ALL ON PROCEDURE refresh_analytics() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION register_user(text, text, text, user_role), authenticate(text, text),
                          set_user_role(integer, user_role) TO scoutbase_app;
GRANT EXECUTE ON PROCEDURE refresh_analytics() TO scoutbase_app;

-- ------------------------------------------------------ row-level security
-- squads: owners see/modify their own; public squads are readable by everyone
ALTER TABLE squads ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS squads_select ON squads;
DROP POLICY IF EXISTS squads_insert ON squads;
DROP POLICY IF EXISTS squads_update ON squads;
DROP POLICY IF EXISTS squads_delete ON squads;
CREATE POLICY squads_select ON squads FOR SELECT
    USING (is_public OR owner_id = app_user_id() OR app_role() = 'admin');
CREATE POLICY squads_insert ON squads FOR INSERT
    WITH CHECK (owner_id = app_user_id());
CREATE POLICY squads_update ON squads FOR UPDATE
    USING (owner_id = app_user_id() OR app_role() = 'admin')
    WITH CHECK (owner_id = app_user_id() OR app_role() = 'admin');
CREATE POLICY squads_delete ON squads FOR DELETE
    USING (owner_id = app_user_id() OR app_role() = 'admin');

-- squad players inherit visibility from their squad (the sub-query is itself RLS-filtered)
ALTER TABLE squad_players ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS sp_select ON squad_players;
DROP POLICY IF EXISTS sp_write ON squad_players;
CREATE POLICY sp_select ON squad_players FOR SELECT
    USING (EXISTS (SELECT 1 FROM squads s WHERE s.squad_id = squad_players.squad_id));
CREATE POLICY sp_write ON squad_players FOR ALL
    USING (EXISTS (SELECT 1 FROM squads s WHERE s.squad_id = squad_players.squad_id
                   AND (s.owner_id = app_user_id() OR app_role() = 'admin')))
    WITH CHECK (EXISTS (SELECT 1 FROM squads s WHERE s.squad_id = squad_players.squad_id
                        AND (s.owner_id = app_user_id() OR app_role() = 'admin')));

-- watchlists are strictly private
ALTER TABLE watchlist ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS wl_owner ON watchlist;
CREATE POLICY wl_owner ON watchlist FOR ALL
    USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id());

-- idempotency keys (and the responses stored with them) belong to one user
ALTER TABLE idempotency_keys ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS idem_owner ON idempotency_keys;
CREATE POLICY idem_owner ON idempotency_keys FOR ALL
    USING (user_id = app_user_id()) WITH CHECK (user_id = app_user_id());

-- reference data: everyone reads, only admins write (defence in depth behind the API check)
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['players', 'clubs', 'transfers', 'market_valuations',
                             'player_club_spells', 'player_citizenships', 'sb_player_links'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_read', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_admin_write', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR SELECT USING (true)', t || '_read', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL USING (app_role() = ''admin'') WITH CHECK (app_role() = ''admin'')',
                       t || '_admin_write', t);
    END LOOP;
END $$;

-- audit log: admins only
ALTER TABLE audit_log ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS audit_admin_read ON audit_log;
CREATE POLICY audit_admin_read ON audit_log FOR SELECT USING (app_role() = 'admin');

-- benchmark schema (read-only copies used by the SQL-vs-NoSQL comparison)
GRANT USAGE ON SCHEMA bench TO scoutbase_app, scoutbase_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA bench TO scoutbase_readonly;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE ON ALL TABLES IN SCHEMA bench TO scoutbase_app;
