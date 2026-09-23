-- =============================================================================
-- Scoutbase | 06 - stored functions, procedures and triggers
-- Custom SQLSTATEs (class SB) let the API turn business-rule violations into
-- friendly HTTP 409 messages:
--   SB001 position mismatch   SB002 club limit     SB003 over budget
--   SB004 settings conflict   SB005 unavailable player
--   SB010-SB013 transfer rules                     SB020 weak password
-- =============================================================================

-- ------------------------------------------------------------ generic helpers
CREATE OR REPLACE FUNCTION arr_reverse(anyarray) RETURNS anyarray
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT ARRAY(SELECT $1[i] FROM generate_subscripts($1, 1) AS s(i) ORDER BY i DESC) $$;

CREATE OR REPLACE FUNCTION trg_touch_updated_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.updated_at := now();
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS t_players_touch ON players;
CREATE TRIGGER t_players_touch BEFORE UPDATE ON players
    FOR EACH ROW EXECUTE FUNCTION trg_touch_updated_at();
DROP TRIGGER IF EXISTS t_squads_touch ON squads;
CREATE TRIGGER t_squads_touch BEFORE UPDATE ON squads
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
DROP TRIGGER IF EXISTS t_audit_squads ON squads;
CREATE TRIGGER t_audit_squads AFTER INSERT OR UPDATE OR DELETE ON squads
    FOR EACH ROW EXECUTE FUNCTION trg_audit('squad_id');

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
-- SQUAD BUILDER RULES (non-standard integrity constraints enforced by triggers)
-- ============================================================================
CREATE OR REPLACE FUNCTION player_fit(p_role text, p_player_id integer) RETURNS smallint
LANGUAGE sql STABLE AS $$
    SELECT pf.fit FROM players p
    JOIN position_fit pf ON pf.role_code = p_role
                        AND pf.position = coalesce(p.position, p.position_group::text)
    WHERE p.player_id = p_player_id
$$;

-- The rules are checked when a player is SIGNED (INSERT, or an UPDATE that puts a
-- different player in the slot). Moving the same player to another slot - which only
-- change_squad_formation() does - re-checks positional fit; other updates (captaincy)
-- change nothing the rules depend on and are not re-checked.
-- Budget semantics: acquisition cost. cost_eur is fixed at signing and never re-priced,
-- so a later valuation change cannot push a squad over budget. Club and position are
-- facts about the player that a transfer or an admin edit can change after signing;
-- such changes are not blocked but surface in squad_violations() (explicit invalid state).
CREATE OR REPLACE FUNCTION trg_squad_player_rules() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_squad    squads%ROWTYPE;
    v_player   players%ROWTYPE;
    v_role     text;
    v_same     integer;
    v_spent    bigint;
    v_signing  boolean := TG_OP = 'INSERT' OR NEW.player_id IS DISTINCT FROM OLD.player_id;
    -- Rows that must not count towards the limits: the row being updated (OLD) and the
    -- occupant of the target slot. The API signs players with INSERT ... ON CONFLICT
    -- DO UPDATE, whose BEFORE INSERT trigger fires while the old occupant is still in
    -- the slot - counting him would reject replacements that are within budget.
    v_exclude  text := CASE WHEN TG_OP = 'UPDATE' THEN OLD.slot_code END;
BEGIN
    IF NOT v_signing THEN
        NEW.cost_eur := OLD.cost_eur;                  -- the price paid at signing never changes
        -- captaincy; or parking in a temporary slot code inside change_squad_formation(),
        -- whose deferred FK to formation_slots guarantees those codes are gone by COMMIT
        IF NEW.slot_code = OLD.slot_code OR NEW.slot_code LIKE '~%' THEN RETURN NEW; END IF;
    END IF;

    -- Row lock on the parent squad serialises concurrent edits of the same squad,
    -- so two simultaneous "add player" requests cannot both pass the budget check.
    SELECT * INTO v_squad FROM squads WHERE squad_id = NEW.squad_id FOR UPDATE;
    SELECT * INTO v_player FROM players WHERE player_id = NEW.player_id;

    IF v_signing AND (v_player.date_of_death IS NOT NULL OR coalesce(v_player.market_value_eur, 0) = 0) THEN
        RAISE EXCEPTION '% is not available (no current market value)', v_player.name
            USING ERRCODE = 'SB005';
    END IF;

    SELECT fs.role_code INTO v_role FROM formation_slots fs
     WHERE fs.formation_id = NEW.formation_id AND fs.slot_code = NEW.slot_code;
    IF player_fit(v_role, NEW.player_id) IS NULL THEN
        RAISE EXCEPTION '% (%) cannot play as % in slot %', v_player.name,
              coalesce(v_player.position, v_player.position_group::text, 'unknown'), v_role, NEW.slot_code
            USING ERRCODE = 'SB001', HINT = 'Pick a player whose position fits this slot.';
    END IF;
    IF NOT v_signing THEN RETURN NEW; END IF;         -- same player in a new seat: club mix and spend unchanged

    NEW.cost_eur := v_player.market_value_eur;        -- acquisition cost, whatever the client sent

    SELECT count(*) INTO v_same
      FROM squad_players sp JOIN players p ON p.player_id = sp.player_id
      JOIN clubs c ON c.club_id = p.current_club_id
     WHERE sp.squad_id = NEW.squad_id
       AND p.current_club_id = v_player.current_club_id
       AND NOT c.is_pseudo
       AND sp.player_id <> NEW.player_id
       AND sp.slot_code IS DISTINCT FROM v_exclude
       AND sp.slot_code <> NEW.slot_code;
    IF v_same >= v_squad.max_per_club THEN
        RAISE EXCEPTION 'Club limit reached: squad already has % player(s) from this club (max %)',
              v_same, v_squad.max_per_club
            USING ERRCODE = 'SB002';
    END IF;

    SELECT coalesce(sum(sp.cost_eur), 0) INTO v_spent
      FROM squad_players sp
     WHERE sp.squad_id = NEW.squad_id
       AND sp.slot_code IS DISTINCT FROM v_exclude
       AND sp.slot_code <> NEW.slot_code
       AND sp.player_id <> NEW.player_id;
    IF v_spent + NEW.cost_eur > v_squad.budget_eur THEN
        RAISE EXCEPTION 'Over budget: signing % (EUR %) would take spending to EUR % (budget EUR %)',
              v_player.name, to_char(NEW.cost_eur, 'FM999G999G999G999'),
              to_char(v_spent + NEW.cost_eur, 'FM999G999G999G999'),
              to_char(v_squad.budget_eur, 'FM999G999G999G999')
            USING ERRCODE = 'SB003';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS t_squad_player_rules ON squad_players;
CREATE TRIGGER t_squad_player_rules BEFORE INSERT OR UPDATE ON squad_players
    FOR EACH ROW EXECUTE FUNCTION trg_squad_player_rules();

-- Bump the squad's version on every lineup change (optimistic concurrency). Transition
-- tables are specific to their event: an INSERT ... ON CONFLICT DO UPDATE that replaces a
-- slot's occupant shows the replaced row only to the UPDATE trigger, so INSERT, UPDATE and
-- DELETE each need their own statement-level trigger.
CREATE OR REPLACE FUNCTION trg_squad_players_bump() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE squads SET version = version + 1
     WHERE squad_id IN (SELECT DISTINCT squad_id FROM changed_rows);
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION trg_squad_players_bump_upd() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE squads SET version = version + 1
     WHERE squad_id IN (SELECT squad_id FROM old_rows UNION SELECT squad_id FROM new_rows);
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS t_squad_players_bump_ins ON squad_players;
CREATE TRIGGER t_squad_players_bump_ins AFTER INSERT ON squad_players
    REFERENCING NEW TABLE AS changed_rows
    FOR EACH STATEMENT EXECUTE FUNCTION trg_squad_players_bump();
DROP TRIGGER IF EXISTS t_squad_players_bump_upd ON squad_players;
CREATE TRIGGER t_squad_players_bump_upd AFTER UPDATE ON squad_players
    REFERENCING OLD TABLE AS old_rows NEW TABLE AS new_rows
    FOR EACH STATEMENT EXECUTE FUNCTION trg_squad_players_bump_upd();
DROP TRIGGER IF EXISTS t_squad_players_bump_del ON squad_players;
CREATE TRIGGER t_squad_players_bump_del AFTER DELETE ON squad_players
    REFERENCING OLD TABLE AS changed_rows
    FOR EACH STATEMENT EXECUTE FUNCTION trg_squad_players_bump();

-- Tightening the budget or the club limit must not invalidate the current lineup.
-- Loosening is always allowed - it is one way to clear a violation that a transfer caused.
CREATE OR REPLACE FUNCTION trg_squad_settings_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_spent bigint;
    v_max   integer;
BEGIN
    IF NEW.budget_eur < OLD.budget_eur THEN
        SELECT coalesce(sum(cost_eur), 0) INTO v_spent FROM squad_players WHERE squad_id = NEW.squad_id;
        IF v_spent > NEW.budget_eur THEN
            RAISE EXCEPTION 'Budget EUR % is below the EUR % already spent on this squad',
                  to_char(NEW.budget_eur, 'FM999G999G999G999'), to_char(v_spent, 'FM999G999G999G999')
                USING ERRCODE = 'SB004';
        END IF;
    END IF;
    IF NEW.max_per_club < OLD.max_per_club THEN
        SELECT coalesce(max(n), 0) INTO v_max FROM (
            SELECT count(*) AS n FROM squad_players sp JOIN players p USING (player_id)
            JOIN clubs c ON c.club_id = p.current_club_id
            WHERE sp.squad_id = NEW.squad_id AND NOT c.is_pseudo
            GROUP BY p.current_club_id) x;
        IF v_max > NEW.max_per_club THEN
            RAISE EXCEPTION 'The squad already has % players from one club (new limit %)', v_max, NEW.max_per_club
                USING ERRCODE = 'SB004';
        END IF;
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS t_squad_settings_guard ON squads;
CREATE TRIGGER t_squad_settings_guard BEFORE UPDATE OF budget_eur, max_per_club ON squads
    FOR EACH ROW EXECUTE FUNCTION trg_squad_settings_guard();

-- Every rule the lineup breaks RIGHT NOW. A signing is checked by the trigger above, but a
-- transfer, a position change or retirement can later make a signed player break a rule;
-- this lists those cases (one row per affected player) so the squad is flagged, not silently
-- invalid. The budget cannot appear: spending is fixed at signing (cost_eur).
CREATE OR REPLACE FUNCTION squad_violations(p_squad_id integer)
RETURNS TABLE (rule text, slot_code text, player_id integer, detail text)
LANGUAGE sql STABLE AS $$
    WITH members AS (
        SELECT sp.slot_code, sp.player_id, fs.role_code, p.name, p.position, p.position_group,
               p.date_of_death, p.market_value_eur, c.name AS club, c.is_pseudo,
               count(*) OVER (PARTITION BY p.current_club_id) AS from_club
        FROM squad_players sp
        JOIN formation_slots fs ON fs.formation_id = sp.formation_id AND fs.slot_code = sp.slot_code
        JOIN players p ON p.player_id = sp.player_id
        LEFT JOIN clubs c ON c.club_id = p.current_club_id
        WHERE sp.squad_id = p_squad_id
    )
    SELECT 'position', m.slot_code, m.player_id,
           format('%s (%s) no longer fits the %s slot', m.name,
                  coalesce(m.position, m.position_group::text, 'no position'), m.role_code)
    FROM members m WHERE player_fit(m.role_code, m.player_id) IS NULL
    UNION ALL
    SELECT 'club_limit', m.slot_code, m.player_id,
           format('%s players from %s (limit %s)', m.from_club, m.club, s.max_per_club)
    FROM members m JOIN squads s ON s.squad_id = p_squad_id
    WHERE NOT m.is_pseudo AND m.from_club > s.max_per_club
    UNION ALL
    SELECT 'unavailable', m.slot_code, m.player_id, format('%s is no longer available', m.name)
    FROM members m WHERE m.date_of_death IS NOT NULL OR coalesce(m.market_value_eur, 0) = 0
    ORDER BY 1, 2
$$;

-- Squad overview (RLS on squads applies because of security_invoker).
-- spent_eur (acquisition cost) is what the budget counts; squad_value_eur is today's value.
CREATE OR REPLACE VIEW v_squad_overview WITH (security_invoker = true) AS
SELECT s.squad_id, s.owner_id, u.username::text AS owner, u.display_name AS owner_name,
       s.name, s.formation_id, f.code AS formation, s.budget_eur, s.max_per_club,
       s.is_public, s.notes, s.version, s.created_at, s.updated_at,
       count(sp.player_id)::int                                        AS players,
       (count(sp.player_id) FILTER (WHERE fs.is_starter))::int         AS starters,
       coalesce(sum(sp.cost_eur), 0)::bigint                           AS spent_eur,
       (s.budget_eur - coalesce(sum(sp.cost_eur), 0))::bigint          AS remaining_eur,
       coalesce(sum(p.market_value_eur), 0)::bigint                    AS squad_value_eur,
       round(avg(age_at(p.date_of_birth)) FILTER (WHERE fs.is_starter), 1) AS avg_age_xi,
       round(avg(r.rating) FILTER (WHERE fs.is_starter), 1)            AS avg_rating_xi,
       count(DISTINCT p.current_club_id)::int                          AS distinct_clubs,
       (SELECT count(*) FROM squad_violations(s.squad_id))::int         AS violations
FROM squads s
JOIN app_users  u ON u.user_id = s.owner_id
JOIN formations f ON f.formation_id = s.formation_id
LEFT JOIN squad_players   sp ON sp.squad_id = s.squad_id
LEFT JOIN formation_slots fs ON fs.formation_id = sp.formation_id AND fs.slot_code = sp.slot_code
LEFT JOIN players         p  ON p.player_id = sp.player_id
LEFT JOIN mv_player_ratings r ON r.player_id = sp.player_id
GROUP BY s.squad_id, u.username, u.display_name, f.code;

-- ------------------------------------------------ formation change (deferred FKs)
CREATE OR REPLACE FUNCTION change_squad_formation(p_squad_id integer, p_formation_id smallint)
RETURNS integer               -- number of players that no longer fit and were released
LANGUAGE plpgsql AS $$
DECLARE
    r          record;
    v_released integer := 0;
BEGIN
    -- both composite FKs are DEFERRABLE: check them at COMMIT, not per statement
    SET CONSTRAINTS fk_sp_squad, fk_sp_slot DEFERRED;
    PERFORM 1 FROM squads WHERE squad_id = p_squad_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'squad % not found', p_squad_id USING ERRCODE = 'P0002'; END IF;

    -- 1) park every player in a temporary slot code
    UPDATE squad_players SET slot_code = '~' || slot_code WHERE squad_id = p_squad_id;
    -- 2) switch formation; ON UPDATE CASCADE rewrites squad_players.formation_id
    UPDATE squads SET formation_id = p_formation_id WHERE squad_id = p_squad_id;
    -- 3) re-seat players with a greedy assignment over all (player, slot) pairs:
    --    keep starters starting and subs on the bench, then best positional fit,
    --    then best rating; a pair is taken only if both player and slot are free
    FOR r IN
        SELECT sp.player_id, fs.slot_code AS new_code
        FROM squad_players sp
        JOIN players p           ON p.player_id = sp.player_id
        JOIN formation_slots fs  ON fs.formation_id = p_formation_id
        JOIN position_fit pf     ON pf.role_code = fs.role_code
                                AND pf.position = coalesce(p.position, p.position_group::text)
        LEFT JOIN mv_player_ratings mr ON mr.player_id = sp.player_id
        WHERE sp.squad_id = p_squad_id
        ORDER BY ((substr(sp.slot_code, 2) NOT LIKE 'SUB%') = fs.is_starter) DESC,
                 fs.is_starter DESC, pf.fit DESC, mr.rating DESC NULLS LAST, fs.sort_order
    LOOP
        CONTINUE WHEN EXISTS (SELECT 1 FROM squad_players x WHERE x.squad_id = p_squad_id
                              AND (x.slot_code = r.new_code
                                   OR (x.player_id = r.player_id AND x.slot_code NOT LIKE '~%')));
        UPDATE squad_players SET slot_code = r.new_code
         WHERE squad_id = p_squad_id AND player_id = r.player_id;
    END LOOP;
    -- anyone still parked could not be placed anywhere: release them
    DELETE FROM squad_players WHERE squad_id = p_squad_id AND slot_code LIKE '~%';
    GET DIAGNOSTICS v_released = ROW_COUNT;
    RETURN v_released;
END $$;

-- ---------------------------------------------------------- chemistry model
-- Link strength between two adjacent slots: same club +2, same league +1,
-- shared nationality +1 (capped at 3).
CREATE OR REPLACE FUNCTION squad_links(p_squad_id integer)
RETURNS TABLE (slot_a text, slot_b text, player_a integer, player_b integer,
               strength smallint, same_club boolean, same_league boolean, same_nation boolean)
LANGUAGE sql STABLE AS $$
    SELECT fl.slot_a, fl.slot_b, pa.player_id, pb.player_id,
           least(3, (CASE WHEN x.same_club THEN 2 ELSE 0 END)
                  + (CASE WHEN x.same_league THEN 1 ELSE 0 END)
                  + (CASE WHEN x.same_nation THEN 1 ELSE 0 END))::smallint,
           x.same_club, x.same_league, x.same_nation
    FROM squads s
    JOIN formation_links fl ON fl.formation_id = s.formation_id
    JOIN squad_players spa  ON spa.squad_id = s.squad_id AND spa.slot_code = fl.slot_a
    JOIN squad_players spb  ON spb.squad_id = s.squad_id AND spb.slot_code = fl.slot_b
    JOIN players pa ON pa.player_id = spa.player_id
    JOIN players pb ON pb.player_id = spb.player_id
    LEFT JOIN clubs ca ON ca.club_id = pa.current_club_id
    LEFT JOIN clubs cb ON cb.club_id = pb.current_club_id
    CROSS JOIN LATERAL (
        SELECT (ca.club_id = cb.club_id AND NOT ca.is_pseudo)          AS same_club,
               (ca.league_id IS NOT NULL AND ca.league_id = cb.league_id) AS same_league,
               EXISTS (SELECT 1 FROM player_citizenships c1
                       JOIN player_citizenships c2 ON c2.country_id = c1.country_id
                       WHERE c1.player_id = pa.player_id AND c2.player_id = pb.player_id) AS same_nation
    ) x
    WHERE s.squad_id = p_squad_id
$$;

CREATE OR REPLACE FUNCTION squad_chemistry(p_squad_id integer)
RETURNS TABLE (slot_code text, player_id integer, fit smallint, links integer,
               link_avg numeric, chemistry smallint)
LANGUAGE sql STABLE AS $$
    WITH l AS (SELECT * FROM squad_links(p_squad_id)),
    per_slot AS (
        SELECT slot, count(*)::int AS links, avg(strength) AS link_avg
        FROM (SELECT slot_a AS slot, strength FROM l UNION ALL SELECT slot_b, strength FROM l) u
        GROUP BY slot
    )
    SELECT sp.slot_code, sp.player_id, player_fit(fs.role_code, sp.player_id),
           coalesce(ps.links, 0), round(coalesce(ps.link_avg, 0), 2),
           CASE WHEN fs.is_starter THEN
               least(10, round(10 * (0.6 * coalesce(ps.link_avg, 0) / 3
                                   + 0.4 * coalesce(player_fit(fs.role_code, sp.player_id), 0) / 100.0)))::smallint
           END
    FROM squad_players sp
    JOIN formation_slots fs ON fs.formation_id = sp.formation_id AND fs.slot_code = sp.slot_code
    LEFT JOIN per_slot ps ON ps.slot = sp.slot_code
    WHERE sp.squad_id = p_squad_id
$$;

-- ---------------------------------------------------- candidate search for a slot
-- Top-N per eligible position via LATERAL + index (pos_key, rating DESC), then merged:
-- within one position the order by rating equals the order by rating*fit, so the
-- merged list is the exact global top-N while each branch reads only a few index rows.
CREATE OR REPLACE FUNCTION suggest_for_slot(
    p_squad_id integer, p_slot text, p_limit integer DEFAULT 12,
    p_search text DEFAULT NULL, p_max_age integer DEFAULT NULL, p_max_value bigint DEFAULT NULL)
RETURNS TABLE (player_id integer, name text, "position" text, club_id integer, club text,
               league text, age integer, market_value_eur bigint, rating smallint,
               fit smallint, score numeric)
LANGUAGE sql STABLE AS $$
    WITH s AS (SELECT * FROM squads WHERE squad_id = p_squad_id),
    slot AS (SELECT fs.* FROM formation_slots fs JOIN s ON fs.formation_id = s.formation_id
             WHERE fs.slot_code = p_slot),
    current_xi AS (
        SELECT sp.slot_code, p.player_id, sp.cost_eur, p.current_club_id, c.is_pseudo
        FROM squad_players sp JOIN players p USING (player_id)
        LEFT JOIN clubs c ON c.club_id = p.current_club_id
        WHERE sp.squad_id = p_squad_id),
    budget_left AS (
        SELECT (SELECT budget_eur FROM s)
             - coalesce((SELECT sum(cost_eur) FROM current_xi WHERE slot_code <> p_slot), 0) AS eur),
    full_clubs AS (
        SELECT current_club_id FROM current_xi
        WHERE slot_code <> p_slot AND current_club_id IS NOT NULL AND NOT coalesce(is_pseudo, false)
        GROUP BY current_club_id HAVING count(*) >= (SELECT max_per_club FROM s)),
    cand AS (
        SELECT pf.fit, x.player_id, x.rating
        FROM slot
        JOIN position_fit pf ON pf.role_code = slot.role_code
        CROSS JOIN LATERAL (
            SELECT r.player_id, r.rating, p.market_value_eur
            FROM mv_player_ratings r
            JOIN players p ON p.player_id = r.player_id
            LEFT JOIN clubs c ON c.club_id = p.current_club_id
            WHERE r.pos_key = pf.position
              AND p.market_value_eur <= (SELECT eur FROM budget_left)
              AND (p_max_value IS NULL OR p.market_value_eur <= p_max_value)
              AND p.player_id NOT IN (SELECT player_id FROM current_xi WHERE slot_code <> p_slot)
              AND (p.current_club_id IS NULL
                   OR p.current_club_id NOT IN (SELECT current_club_id FROM full_clubs))
              AND NOT coalesce(c.is_pseudo, false)
              AND (p_search IS NULL OR p.search_text LIKE '%' || lower(f_unaccent(p_search)) || '%')
              AND (p_max_age IS NULL OR p.date_of_birth > data_as_of() - make_interval(years => p_max_age + 1))
            ORDER BY r.rating DESC, p.market_value_eur ASC
            LIMIT p_limit
        ) x
    )
    SELECT p.player_id, p.name, coalesce(p.position, p.position_group::text), c.club_id, c.name,
           l.name, age_at(p.date_of_birth), p.market_value_eur, cand.rating, cand.fit,
           round(cand.rating * cand.fit / 100.0, 1) AS score
    FROM cand
    JOIN players p           ON p.player_id = cand.player_id
    LEFT JOIN clubs c        ON c.club_id = p.current_club_id
    LEFT JOIN competitions l ON l.competition_id = c.league_id
    ORDER BY score DESC, p.market_value_eur ASC
    LIMIT p_limit
$$;

-- --------------------------------------------- auto-complete: fair-share greedy
-- Fills empty slots with the best-rated eligible player that fits within a
-- weighted "fair share" of the remaining budget. Every INSERT still goes
-- through t_squad_player_rules, so the result is valid by construction.
DROP FUNCTION IF EXISTS auto_fill_squad(integer, boolean);
CREATE OR REPLACE FUNCTION auto_fill_squad(p_squad_id integer, p_include_bench boolean DEFAULT false,
                                           p_max_age integer DEFAULT NULL)
RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    v_squad   squads%ROWTYPE;
    r         record;
    v_pick    record;
    v_spent   bigint;
    v_weights numeric;
    v_cap     bigint;
    v_filled  integer := 0;
BEGIN
    SELECT * INTO v_squad FROM squads WHERE squad_id = p_squad_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'squad % not found', p_squad_id USING ERRCODE = 'P0002'; END IF;

    CREATE TEMP TABLE IF NOT EXISTS _fill_slots (slot_code text, w numeric, ord int) ON COMMIT DROP;
    TRUNCATE _fill_slots;
    INSERT INTO _fill_slots
    SELECT fs.slot_code,
           CASE fs.role_code WHEN 'ST' THEN 1.6 WHEN 'LW' THEN 1.4 WHEN 'RW' THEN 1.4 WHEN 'AM' THEN 1.3
                             WHEN 'CM' THEN 1.1 WHEN 'GK' THEN 0.7 WHEN 'SUB' THEN 0.35 ELSE 1.0 END,
           fs.sort_order
    FROM formation_slots fs
    WHERE fs.formation_id = v_squad.formation_id
      AND (fs.is_starter OR p_include_bench)
      AND NOT EXISTS (SELECT 1 FROM squad_players sp WHERE sp.squad_id = p_squad_id AND sp.slot_code = fs.slot_code);

    FOR r IN SELECT * FROM _fill_slots ORDER BY w DESC, ord LOOP
        SELECT coalesce(sum(sp.cost_eur), 0) INTO v_spent
          FROM squad_players sp WHERE sp.squad_id = p_squad_id;
        SELECT sum(w) INTO v_weights FROM _fill_slots f
         WHERE NOT EXISTS (SELECT 1 FROM squad_players sp WHERE sp.squad_id = p_squad_id AND sp.slot_code = f.slot_code);
        v_cap := floor((v_squad.budget_eur - v_spent) * r.w / nullif(v_weights, 0));
        SELECT * INTO v_pick FROM suggest_for_slot(p_squad_id, r.slot_code, 1, NULL, p_max_age, v_cap);
        IF v_pick.player_id IS NOT NULL THEN
            INSERT INTO squad_players (squad_id, formation_id, slot_code, player_id)
            VALUES (p_squad_id, v_squad.formation_id, r.slot_code, v_pick.player_id);
            v_filled := v_filled + 1;
        END IF;
    END LOOP;
    RETURN v_filled;
END $$;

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

-- "Six degrees": shortest teammate path via BIDIRECTIONAL breadth-first search.
-- Two recursive CTEs expand <= p_side hops from each end; any path of length
-- <= 2*p_side has a midpoint reached from both sides, so min(len) is optimal.
CREATE OR REPLACE FUNCTION teammate_path(p_from integer, p_to integer, p_side integer DEFAULT 3)
RETURNS integer[]
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE
    fa(node, depth, path) AS (
        SELECT p_from, 0, ARRAY[p_from]
        UNION ALL
        SELECT n.mate, fa.depth + 1, fa.path || n.mate
        FROM fa CROSS JOIN LATERAL teammates_of(fa.node) AS n(mate)
        WHERE fa.depth < p_side AND n.mate <> ALL (fa.path) AND fa.node <> p_to
    ),
    fb(node, depth, path) AS (
        SELECT p_to, 0, ARRAY[p_to]
        UNION ALL
        SELECT n.mate, fb.depth + 1, fb.path || n.mate
        FROM fb CROSS JOIN LATERAL teammates_of(fb.node) AS n(mate)
        WHERE fb.depth < p_side AND n.mate <> ALL (fb.path) AND fb.node <> p_from
    ),
    best_a AS (SELECT DISTINCT ON (node) node, depth, path FROM fa ORDER BY node, depth),
    best_b AS (SELECT DISTINCT ON (node) node, depth, path FROM fb ORDER BY node, depth)
    SELECT a.path || arr_reverse(b.path[1:b.depth])
    FROM best_a a JOIN best_b b USING (node)
    ORDER BY a.depth + b.depth, a.path
    LIMIT 1
$$;

-- club hierarchy (first team -> B team -> U19 ...) with SQL-standard CYCLE detection
CREATE OR REPLACE FUNCTION club_family(p_club_id integer)
RETURNS TABLE (club_id integer, name text, parent_club_id integer, depth integer)
LANGUAGE sql STABLE AS $$
    WITH RECURSIVE tree(club_id, name, parent_club_id, depth) AS (
        SELECT c.club_id, c.name, NULL::integer, 0 FROM clubs c WHERE c.club_id = p_club_id
        UNION ALL
        SELECT ch.club_id, ch.name, t.club_id, t.depth + 1
        FROM tree t
        JOIN club_affiliations a ON a.parent_club_id = t.club_id
        JOIN clubs ch ON ch.club_id = a.child_club_id
        WHERE t.depth < 4
    ) CYCLE club_id SET is_cycle USING visited
    SELECT club_id, name, parent_club_id, depth FROM tree WHERE NOT is_cycle
$$;

-- ============================================================================
-- AUTHENTICATION (password hashes never leave the database)
-- ============================================================================
CREATE OR REPLACE FUNCTION register_user(p_username text, p_display_name text, p_password text,
                                         p_role user_role DEFAULT 'scout')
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
    INSERT INTO app_users (username, display_name, password_hash, role)
    VALUES (p_username, p_display_name, crypt(p_password, gen_salt('bf', 10)), p_role)
    RETURNING user_id INTO v_id;
    RETURN v_id;
END $$;

CREATE OR REPLACE FUNCTION authenticate(p_username text, p_password text)
RETURNS TABLE (user_id integer, username text, display_name text, role user_role)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    RETURN QUERY
    UPDATE app_users u SET last_login_at = now()
     WHERE u.username = p_username
       AND u.password_hash = crypt(p_password, u.password_hash)
    RETURNING u.user_id, u.username::text, u.display_name, u.role;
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

-- ============================================================================
-- MAINTENANCE
-- ============================================================================
CREATE OR REPLACE PROCEDURE refresh_analytics()
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    REFRESH MATERIALIZED VIEW CONCURRENTLY mv_player_ratings;
    REFRESH MATERIALIZED VIEW CONCURRENTLY mv_club_finances;
    REFRESH MATERIALIZED VIEW CONCURRENTLY mv_value_momentum;
END $$;
