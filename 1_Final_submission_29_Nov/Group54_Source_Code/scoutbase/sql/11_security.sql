-- =============================================================================
-- Scoutbase | 11 - least-privilege roles, column privileges and row-level security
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
                formations, slot_roles, position_fit, formation_slots, pipeline_transitions,
                app_settings, mv_club_finances,
                v_player_card, v_transfer_feed, v_injury_profile, v_player_features, v_value_gap,
                ai_valuations, mv_player_ratings, mv_value_momentum
      TO scoutbase_app, scoutbase_readonly;

-- the application may read user profiles but NEVER the password hash column; it may change a
-- display name, but club membership and its verification only through set_user_club() (admins)
GRANT SELECT (user_id, username, display_name, role, club_id, club_verified, created_at, last_login_at)
      ON app_users TO scoutbase_app;
GRANT UPDATE (display_name) ON app_users TO scoutbase_app;

-- ------------------------------------------------------------ write access
-- recruitment data; row-level security below decides WHICH rows (club staff, owners, roles)
GRANT SELECT, INSERT, UPDATE, DELETE ON targets, transfer_plans, plan_slots, plan_departures TO scoutbase_app;
GRANT SELECT ON target_events, v_plan_overview TO scoutbase_app;   -- history: written only by its trigger
-- the sync worker (same login) re-scores players an admin changed with the trained model
GRANT SELECT, INSERT, UPDATE, DELETE ON ai_valuations TO scoutbase_app;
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
REVOKE ALL ON FUNCTION register_user(text, text, text, user_role, integer), authenticate(text, text),
                       set_user_role(integer, user_role), set_user_club(integer, integer, boolean),
                       app_home_club(), app_staff_club() FROM PUBLIC;
REVOKE ALL ON FUNCTION trg_target_history() FROM PUBLIC;
REVOKE ALL ON PROCEDURE refresh_analytics() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION register_user(text, text, text, user_role, integer), authenticate(text, text),
                          set_user_role(integer, user_role), set_user_club(integer, integer, boolean),
                          app_home_club(), app_staff_club() TO scoutbase_app;
GRANT EXECUTE ON PROCEDURE refresh_analytics() TO scoutbase_app;

-- ------------------------------------------------------ row-level security
-- Recruitment data is multi-tenant by club. A person sees:
--   * everything they created themselves (owner / added_by),
--   * the SHARED data of the club they work for, once an admin has verified the membership
--     (app_staff_club() is NULL until then - a self-declared club grants nothing),
--   * everything, if they are an admin.
-- Writes are tied to the writer's own club (app_home_club()), and the policies add role
-- rules: only managers hold transfer plans (budget authority).

-- the shortlist is shared by the club's recruitment staff
ALTER TABLE targets ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS targets_select ON targets;
DROP POLICY IF EXISTS targets_insert ON targets;
DROP POLICY IF EXISTS targets_update ON targets;
DROP POLICY IF EXISTS targets_delete ON targets;
CREATE POLICY targets_select ON targets FOR SELECT
    USING (added_by = app_user_id() OR club_id = (SELECT app_staff_club()) OR app_role() = 'admin');
CREATE POLICY targets_insert ON targets FOR INSERT
    WITH CHECK (added_by = app_user_id() AND club_id = (SELECT app_home_club()));
CREATE POLICY targets_update ON targets FOR UPDATE
    USING (added_by = app_user_id() OR club_id = (SELECT app_staff_club()) OR app_role() = 'admin')
    WITH CHECK (added_by = app_user_id() OR club_id = (SELECT app_staff_club()) OR app_role() = 'admin');
-- removing a target: whoever added it, or the club's manager
CREATE POLICY targets_delete ON targets FOR DELETE
    USING (added_by = app_user_id() OR app_role() = 'admin'
           OR (club_id = (SELECT app_staff_club()) AND app_role() = 'manager'));

-- history follows its target (the sub-query is itself filtered by the policies above)
ALTER TABLE target_events ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS target_events_select ON target_events;
CREATE POLICY target_events_select ON target_events FOR SELECT
    USING (EXISTS (SELECT 1 FROM targets t WHERE t.target_id = target_events.target_id));

-- transfer plans: the owner edits; shared plans are read by the club's verified staff
ALTER TABLE transfer_plans ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS plans_select ON transfer_plans;
DROP POLICY IF EXISTS plans_insert ON transfer_plans;
DROP POLICY IF EXISTS plans_update ON transfer_plans;
DROP POLICY IF EXISTS plans_delete ON transfer_plans;
CREATE POLICY plans_select ON transfer_plans FOR SELECT
    USING (owner_id = app_user_id() OR (is_shared AND club_id = (SELECT app_staff_club()))
           OR app_role() = 'admin');
CREATE POLICY plans_insert ON transfer_plans FOR INSERT
    WITH CHECK (owner_id = app_user_id() AND club_id = (SELECT app_home_club())
                AND app_role() IN ('manager', 'admin'));
CREATE POLICY plans_update ON transfer_plans FOR UPDATE
    USING (owner_id = app_user_id() OR app_role() = 'admin')
    WITH CHECK (owner_id = app_user_id() OR app_role() = 'admin');
CREATE POLICY plans_delete ON transfer_plans FOR DELETE
    USING (owner_id = app_user_id() OR app_role() = 'admin');

-- a plan's lineup and departures inherit visibility from the plan (the sub-query is itself
-- RLS-filtered); only the plan's owner (or an admin) changes them
DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['plan_slots', 'plan_departures'] LOOP
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_select', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_write', t);
        EXECUTE format('CREATE POLICY %I ON %I FOR SELECT USING (EXISTS (SELECT 1 FROM transfer_plans tp '
                       'WHERE tp.plan_id = %I.plan_id))', t || '_select', t, t);
        EXECUTE format('CREATE POLICY %I ON %I FOR ALL USING (EXISTS (SELECT 1 FROM transfer_plans tp '
                       'WHERE tp.plan_id = %I.plan_id AND (tp.owner_id = app_user_id() OR app_role() = ''admin''))) '
                       'WITH CHECK (EXISTS (SELECT 1 FROM transfer_plans tp WHERE tp.plan_id = %I.plan_id '
                       'AND (tp.owner_id = app_user_id() OR app_role() = ''admin'')))', t || '_write', t, t, t);
    END LOOP;
END $$;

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
