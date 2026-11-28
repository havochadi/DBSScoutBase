-- =============================================================================
-- Scoutbase | 06 - stored functions, procedures and triggers
-- Custom SQLSTATEs (class SB) let the API turn business-rule violations into
-- friendly HTTP 409 messages (the recruitment rules SB001-SB008 and SB030-SB032
-- are listed in 09_recruitment.sql):
--   SB010-SB013 transfer rules                     SB020 weak password
-- =============================================================================

CREATE OR REPLACE FUNCTION trg_touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS t_players_touch ON players;
CREATE TRIGGER t_players_touch BEFORE UPDATE ON players
    FOR EACH ROW EXECUTE FUNCTION trg_touch_updated_at();

-- ------------------------------------------------------------------ audit log
-- SECURITY DEFINER: the application role has no INSERT/UPDATE/DELETE privilege
-- on audit_log, so it cannot forge or erase history - only this trigger writes.
CREATE OR REPLACE FUNCTION trg_audit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    v_old jsonb;
    v_new jsonb;
    v_full jsonb;
    v_key text := TG_ARGV[0];
BEGIN
    IF TG_OP <> 'INSERT' THEN v_old := to_jsonb(OLD) - 'updated_at' - 'search_text' - 'version'; END IF;
    IF TG_OP <> 'DELETE' THEN v_new := to_jsonb(NEW) - 'updated_at' - 'search_text' - 'version'; END IF;
    v_full := coalesce(v_new, v_old);
    IF TG_OP = 'UPDATE' THEN                       -- keep only the columns that changed
        SELECT jsonb_object_agg(n.key, n.value) INTO v_new
        FROM jsonb_each(v_new) n WHERE v_old -> n.key IS DISTINCT FROM n.value;
        IF v_new IS NULL THEN RETURN NULL; END IF;  -- no meaningful change
        SELECT jsonb_object_agg(n.key, v_old -> n.key) INTO v_old FROM jsonb_each(v_new) n;
    END IF;
    INSERT INTO audit_log (table_name, operation, row_key, old_data, new_data, app_user_id)
    VALUES (TG_TABLE_NAME, TG_OP, jsonb_build_object(v_key, v_full -> v_key), v_old, v_new, app_user_id());
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS t_audit_players ON players;
CREATE TRIGGER t_audit_players AFTER INSERT OR UPDATE OR DELETE ON players
    FOR EACH ROW EXECUTE FUNCTION trg_audit('player_id');
DROP TRIGGER IF EXISTS t_audit_transfers ON transfers;
CREATE TRIGGER t_audit_transfers AFTER INSERT OR UPDATE OR DELETE ON transfers
    FOR EACH ROW EXECUTE FUNCTION trg_audit('transfer_id');
DROP TRIGGER IF EXISTS t_audit_clubs ON clubs;
CREATE TRIGGER t_audit_clubs AFTER INSERT OR UPDATE OR DELETE ON clubs
    FOR EACH ROW EXECUTE FUNCTION trg_audit('club_id');

-- ------------------------------------- keep players' current/peak value in sync
CREATE OR REPLACE FUNCTION trg_valuation_sync() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_pid integer := coalesce(NEW.player_id, OLD.player_id);
BEGIN
    UPDATE players p
       SET market_value_eur  = cur.value_eur,
           market_value_date = cur.valuation_date,
           peak_value_eur    = pk.peak
      FROM (SELECT NULL) dummy
      LEFT JOIN LATERAL (SELECT value_eur, valuation_date FROM market_valuations
                          WHERE player_id = v_pid ORDER BY valuation_date DESC LIMIT 1) cur ON true
      LEFT JOIN LATERAL (SELECT max(value_eur) AS peak FROM market_valuations WHERE player_id = v_pid) pk ON true
     WHERE p.player_id = v_pid;
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS t_valuation_sync ON market_valuations;
CREATE TRIGGER t_valuation_sync AFTER INSERT OR UPDATE OR DELETE ON market_valuations
    FOR EACH ROW EXECUTE FUNCTION trg_valuation_sync();

-- ------------------------------------ transactional outbox (PostgreSQL -> MongoDB)
-- MongoDB keeps derived copies of these tables (player_docs, teammate_graph) and tm_id
-- references to players. Any change enqueues the affected player(s) in the SAME
-- transaction; app/sync.py rebuilds their documents from the committed state. One row
-- per changed row (a cascade can queue a player many times): the worker de-duplicates.
-- TG_ARGV names the column(s) holding player ids.
CREATE OR REPLACE FUNCTION trg_outbox_player() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_col text;
    v_new jsonb := CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END;
    v_old jsonb := CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END;
BEGIN
    FOREACH v_col IN ARRAY TG_ARGV LOOP
        INSERT INTO sync_outbox (topic, entity_id)
        SELECT DISTINCT 'player'::text, id::integer
        FROM unnest(ARRAY[v_new ->> v_col, v_old ->> v_col]) AS id
        WHERE id IS NOT NULL;
    END LOOP;
    RETURN NULL;
END $$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['players', 'player_citizenships', 'market_valuations', 'transfers', 'injuries'] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS t_outbox ON %I', t);
        EXECUTE format('CREATE TRIGGER t_outbox AFTER INSERT OR UPDATE OR DELETE ON %I '
                       'FOR EACH ROW EXECUTE FUNCTION trg_outbox_player(''player_id'')', t);
    END LOOP;
END $$;
DROP TRIGGER IF EXISTS t_outbox ON teammate_links;
CREATE TRIGGER t_outbox AFTER INSERT OR UPDATE OR DELETE ON teammate_links
    FOR EACH ROW EXECUTE FUNCTION trg_outbox_player('player_id', 'teammate_id');

-- ============================================================================
-- POSITIONAL FIT (shared by the squad audit, the target finder and transfer plans)
-- ============================================================================
-- How well a player's detailed position fits a role (1-100), NULL = cannot play there.
CREATE OR REPLACE FUNCTION player_fit(p_role text, p_player_id integer) RETURNS smallint
LANGUAGE sql STABLE AS $$
    SELECT pf.fit FROM players p
    JOIN position_fit pf ON pf.role_code = p_role
                        AND pf.position = coalesce(p.position, p.position_group::text)
    WHERE p.player_id = p_player_id
$$;

-- Rank of an application role, for rules such as "only a manager may open negotiations".
-- 'system' is the setup scripts.
CREATE OR REPLACE FUNCTION role_rank(p_role text) RETURNS integer
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT CASE p_role WHEN 'scout' THEN 1 WHEN 'manager' THEN 2 WHEN 'admin' THEN 3 WHEN 'system' THEN 3 ELSE 0 END
$$;

-- ============================================================================
-- TRANSFERS (transactional stored function)
-- ============================================================================
CREATE OR REPLACE FUNCTION record_transfer(
    p_player_id integer, p_to_club_id integer, p_date date,
    p_fee_eur bigint DEFAULT 0, p_kind transfer_kind DEFAULT 'Transfer',
    p_new_value_eur bigint DEFAULT NULL)
RETURNS bigint
LANGUAGE plpgsql AS $$
DECLARE
    v_player  players%ROWTYPE;
    v_last    date;
    v_from    integer;
    v_id      bigint;
BEGIN
    IF app_role() <> 'admin' THEN
        RAISE EXCEPTION 'only admins can record transfers' USING ERRCODE = '42501';
    END IF;
    -- pessimistic lock: no concurrent transfer of the same player can interleave
    SELECT * INTO v_player FROM players WHERE player_id = p_player_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'player % not found', p_player_id USING ERRCODE = 'SB010'; END IF;
    IF v_player.date_of_death IS NOT NULL THEN
        RAISE EXCEPTION '% is deceased', v_player.name USING ERRCODE = 'SB011';
    END IF;
    IF v_player.current_club_id = p_to_club_id THEN
        RAISE EXCEPTION '% already plays for this club', v_player.name USING ERRCODE = 'SB012';
    END IF;
    SELECT max(transfer_date) INTO v_last FROM transfers WHERE player_id = p_player_id;
    IF v_last IS NOT NULL AND p_date <= v_last THEN
        RAISE EXCEPTION 'Transfers must be chronological: % is not after the latest move (%)', p_date, v_last
            USING ERRCODE = 'SB013';
    END IF;
    v_from := coalesce(v_player.current_club_id,
                       (SELECT club_id FROM clubs WHERE is_pseudo AND name = 'Without Club' LIMIT 1));

    INSERT INTO transfers (player_id, season_start, transfer_date, from_club_id, to_club_id, kind,
                           fee_eur, market_value_eur, recorded_by, recorded_at)
    VALUES (p_player_id,
            CASE WHEN extract(month FROM p_date) >= 7 THEN extract(year FROM p_date)
                 ELSE extract(year FROM p_date) - 1 END,
            p_date, v_from, p_to_club_id, p_kind, p_fee_eur, v_player.market_value_eur,
            app_user_id(), now())
    RETURNING transfer_id INTO v_id;

    -- close the previous spell and open the new one (exclusion constraint checks overlap);
    -- a recorded move also settles a previously uncertain end date
    UPDATE player_club_spells
       SET during = daterange(lower(during), p_date, '[)'), end_uncertain = FALSE
     WHERE player_id = p_player_id AND upper_inf(during) AND lower(during) < p_date;
    INSERT INTO player_club_spells (player_id, club_id, during, via_kind, transfer_id)
    VALUES (p_player_id, p_to_club_id, daterange(p_date, NULL, '[)'), p_kind, v_id);

    UPDATE players
       SET current_club_id      = p_to_club_id,
           on_loan_from_club_id = CASE WHEN p_kind = 'Loan' AND v_from <> p_to_club_id THEN v_from END,
           joined_on            = p_date,
           contract_expires     = CASE WHEN contract_expires < p_date THEN NULL ELSE contract_expires END
     WHERE player_id = p_player_id;

    IF p_new_value_eur IS NOT NULL THEN
        INSERT INTO market_valuations (player_id, valuation_date, value_eur)
        VALUES (p_player_id, p_date, p_new_value_eur)
        ON CONFLICT (player_id, valuation_date) DO UPDATE SET value_eur = EXCLUDED.value_eur;
    END IF;
    RETURN v_id;
END $$;

-- ============================================================================
-- GRAPH QUERIES (recursive CTEs)
-- ============================================================================
-- undirected neighbourhood of a player (edges are stored one-way)
CREATE OR REPLACE FUNCTION teammates_of(p_player_id integer) RETURNS SETOF integer
LANGUAGE sql STABLE AS $$
    SELECT teammate_id FROM teammate_links WHERE player_id = p_player_id
    UNION
    SELECT player_id FROM teammate_links WHERE teammate_id = p_player_id
$$;

-- ego network up to 3 hops (recursive CTE with cycle prevention)
CREATE OR REPLACE FUNCTION teammate_network(p_player_id integer, p_depth integer DEFAULT 2)
RETURNS TABLE (player_id integer, depth integer, via integer)
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE walk(player_id, depth, via, path) AS (
        SELECT p_player_id, 0, NULL::integer, ARRAY[p_player_id]
        UNION ALL
        SELECT n.mate, w.depth + 1, w.player_id, w.path || n.mate
        FROM walk w
        CROSS JOIN LATERAL teammates_of(w.player_id) AS n(mate)
        WHERE w.depth < least(p_depth, 3)
          AND n.mate <> ALL (w.path)
    )
    SELECT DISTINCT ON (player_id) player_id, depth, via
    FROM walk
    ORDER BY player_id, depth, via
$$;

-- ============================================================================
-- AUTHENTICATION (password hashes never leave the database)
-- ============================================================================
DROP FUNCTION IF EXISTS register_user(text, text, text, user_role);
DROP FUNCTION IF EXISTS authenticate(text, text);
-- A new account is a scout of the club it names. The club is self-declared, so it is NOT
-- verified: the person can work on their own targets and plans for that club, but sees the
-- club's shared recruitment data only after an admin verifies the membership.
CREATE OR REPLACE FUNCTION register_user(p_username text, p_display_name text, p_password text,
                                         p_role user_role DEFAULT 'scout', p_club_id integer DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    v_id integer;
BEGIN
    IF length(coalesce(p_password, '')) < 8 THEN
        RAISE EXCEPTION 'Password must be at least 8 characters' USING ERRCODE = 'SB020';
    END IF;
    IF p_role <> 'scout' AND app_role() NOT IN ('admin', 'system') THEN
        RAISE EXCEPTION 'Only admins can create % accounts', p_role USING ERRCODE = '42501';
    END IF;
    IF p_club_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM clubs WHERE club_id = p_club_id AND NOT is_pseudo) THEN
        RAISE EXCEPTION 'Unknown club %', p_club_id USING ERRCODE = 'SB008';
    END IF;
    INSERT INTO app_users (username, display_name, password_hash, role, club_id, club_verified)
    VALUES (p_username, p_display_name, crypt(p_password, gen_salt('bf', 10)), p_role, p_club_id,
            p_club_id IS NOT NULL AND app_role() IN ('admin', 'system'))
    RETURNING user_id INTO v_id;
    RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION authenticate(p_username text, p_password text)
RETURNS TABLE (user_id integer, username text, display_name text, role user_role,
               club_id integer, club_verified boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    RETURN QUERY
    UPDATE app_users u SET last_login_at = now()
     WHERE u.username = p_username
       AND u.password_hash = crypt(p_password, u.password_hash)
    RETURNING u.user_id, u.username::text, u.display_name, u.role, u.club_id, u.club_verified;
    IF NOT FOUND THEN
        PERFORM crypt(p_password, gen_salt('bf', 10));   -- equalise timing for unknown users
    END IF;
END $$;

CREATE OR REPLACE FUNCTION set_user_role(p_user_id integer, p_role user_role)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF app_role() <> 'admin' THEN
        RAISE EXCEPTION 'only admins can change roles' USING ERRCODE = '42501';
    END IF;
    UPDATE app_users SET role = p_role WHERE user_id = p_user_id;
END $$;

-- Admins move staff between clubs and verify memberships (the app login cannot UPDATE
-- these columns directly: see the column privileges in 11_security.sql).
CREATE OR REPLACE FUNCTION set_user_club(p_user_id integer, p_club_id integer, p_verified boolean DEFAULT TRUE)
RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF app_role() NOT IN ('admin', 'system') THEN
        RAISE EXCEPTION 'only admins can change club memberships' USING ERRCODE = '42501';
    END IF;
    UPDATE app_users SET club_id = p_club_id, club_verified = p_club_id IS NOT NULL AND p_verified
     WHERE user_id = p_user_id;
END $$;

-- The club whose recruitment data the current user may write (declared club) and the club
-- whose SHARED data they may read (verified club only). Row-level security policies call these.
CREATE OR REPLACE FUNCTION app_home_club() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT club_id FROM app_users WHERE user_id = app_user_id()
$$;

CREATE OR REPLACE FUNCTION app_staff_club() RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    SELECT club_id FROM app_users WHERE user_id = app_user_id() AND club_verified
$$;

-- ============================================================================
-- MAINTENANCE
-- ============================================================================
CREATE OR REPLACE PROCEDURE refresh_analytics()
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    REFRESH MATERIALIZED VIEW CONCURRENTLY mv_player_ratings;
    REFRESH MATERIALIZED VIEW CONCURRENTLY mv_value_momentum;
    REFRESH MATERIALIZED VIEW CONCURRENTLY mv_club_finances;
END $$;
