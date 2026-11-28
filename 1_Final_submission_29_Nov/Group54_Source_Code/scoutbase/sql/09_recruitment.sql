-- =============================================================================
-- Scoutbase | 09 - the recruitment layer: what a manager uses to decide who to buy
--
--   1. pipeline         targets + a state machine (identified -> ... -> signed), with history
--   2. transfer plans   transfer_plans + plan_slots + plan_departures: next season's squad,
--                       inside a budget that counts the money raised by sales
--   3. squad audit      club_squad()            who do I have: age, contract, form, value, fitness
--   4. needs analysis   club_needs()            where am I weakest, against my own league
--   5. target finder    recruitment_targets()   who should I buy for that need, ranked and explained
-- (tables and keys are declared here rather than in 02/03: they start empty, so there is no
--  bulk load to defer constraint validation for)
--
-- Business rules are enforced here, not in the API. Custom SQLSTATEs:
--   SB001 player cannot play in that slot        SB003 over budget
--   SB004 settings conflict                      SB005 player unavailable (no value / deceased)
--   SB006 player both in the lineup and leaving  SB007 departure is not one of the club's players
--   SB008 not club staff / no club               SB030 target already plays for the club
--   SB031 illegal pipeline move                  SB032 pipeline move needs a higher role
-- =============================================================================

DO $$ BEGIN
    CREATE TYPE target_status  AS ENUM ('identified', 'scouting', 'shortlisted', 'negotiating', 'signed', 'rejected');
    CREATE TYPE departure_kind AS ENUM ('sell', 'loan', 'release');
    CREATE TYPE plan_source    AS ENUM ('squad', 'signing');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- the roles a squad is analysed in (the formation roles without wing-backs, wide midfielders, bench)
CREATE OR REPLACE FUNCTION need_roles() RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT ARRAY['GK', 'CB', 'LB', 'RB', 'DM', 'CM', 'AM', 'LW', 'RW', 'ST']
$$;

-- season_start of the last COMPLETED season on the snapshot date (2024 = 2024/25)
CREATE OR REPLACE FUNCTION last_season() RETURNS integer
LANGUAGE sql STABLE AS $$
    SELECT (CASE WHEN extract(month FROM data_as_of()) >= 7 THEN extract(year FROM data_as_of())
                 ELSE extract(year FROM data_as_of()) - 1 END)::int - 1
$$;

-- ============================================================================
-- 1. RECRUITMENT PIPELINE (a state machine enforced by the database)
-- ============================================================================
-- Legal moves and the least senior role allowed to make each one: scouts build the list,
-- only a manager opens negotiations, closes a deal or re-opens a rejected target.
CREATE TABLE IF NOT EXISTS pipeline_transitions (
    from_status  target_status NOT NULL,
    to_status    target_status NOT NULL,
    min_role     user_role     NOT NULL,
    PRIMARY KEY (from_status, to_status),
    CHECK (from_status <> to_status)
);
INSERT INTO pipeline_transitions (from_status, to_status, min_role) VALUES
    ('identified',  'scouting',    'scout'),   ('identified',  'shortlisted', 'scout'),
    ('identified',  'rejected',    'scout'),
    ('scouting',    'shortlisted', 'scout'),   ('scouting',    'identified',  'scout'),
    ('scouting',    'rejected',    'scout'),
    ('shortlisted', 'scouting',    'scout'),   ('shortlisted', 'negotiating', 'manager'),
    ('shortlisted', 'rejected',    'manager'),
    ('negotiating', 'shortlisted', 'manager'), ('negotiating', 'signed',      'manager'),
    ('negotiating', 'rejected',    'manager'),
    ('rejected',    'identified',  'manager')
ON CONFLICT DO NOTHING;

-- A club's interest in a player. One row per (club, player): the whole recruitment staff
-- works on the same list (row-level security shares it with the club's verified staff).
CREATE TABLE IF NOT EXISTS targets (
    target_id          INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    club_id            INTEGER NOT NULL REFERENCES clubs ON DELETE CASCADE,
    player_id          INTEGER NOT NULL REFERENCES players ON DELETE CASCADE,
    added_by           INTEGER NOT NULL REFERENCES app_users ON DELETE CASCADE,
    role_code          TEXT REFERENCES slot_roles ON DELETE SET NULL,     -- the need he would fill
    status             target_status NOT NULL DEFAULT 'identified',
    priority           SMALLINT NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),
    max_fee_eur        eur CHECK (max_fee_eur <= 2000000000),             -- most the club will pay
    notes              TEXT CHECK (length(notes) <= 1000),
    version            INTEGER NOT NULL DEFAULT 1,
    added_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    status_changed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (club_id, player_id),
    -- nobody negotiates without a ceiling
    CONSTRAINT targets_fee_before_negotiation
        CHECK (status NOT IN ('negotiating', 'signed') OR max_fee_eur IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS ix_targets_club_status ON targets (club_id, status, priority);
CREATE INDEX IF NOT EXISTS ix_targets_player ON targets (player_id);

-- every status change, written only by the trigger below (append-only history)
CREATE TABLE IF NOT EXISTS target_events (
    event_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    target_id    INTEGER NOT NULL REFERENCES targets ON DELETE CASCADE,
    from_status  target_status,                    -- NULL = added to the list
    to_status    target_status NOT NULL,
    changed_by   INTEGER REFERENCES app_users ON DELETE SET NULL,
    changed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_target_events_target ON target_events (target_id, changed_at);

CREATE OR REPLACE FUNCTION trg_target_rules() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_player  players%ROWTYPE;
    v_rule    pipeline_transitions%ROWTYPE;
BEGIN
    IF TG_OP = 'INSERT' THEN
        SELECT * INTO v_player FROM players WHERE player_id = NEW.player_id;
        IF NOT FOUND THEN RAISE EXCEPTION 'Unknown player %', NEW.player_id USING ERRCODE = 'P0002'; END IF;
        IF v_player.current_club_id = NEW.club_id OR v_player.on_loan_from_club_id = NEW.club_id THEN
            RAISE EXCEPTION '% already plays for this club', v_player.name USING ERRCODE = 'SB030';
        END IF;
        IF v_player.date_of_death IS NOT NULL OR coalesce(v_player.market_value_eur, 0) = 0 THEN
            RAISE EXCEPTION '% is not available (no current market value)', v_player.name USING ERRCODE = 'SB005';
        END IF;
        IF NEW.status <> 'identified' THEN
            RAISE EXCEPTION 'A new target starts as identified' USING ERRCODE = 'SB031';
        END IF;
        NEW.status_changed_at := now();
        RETURN NEW;
    END IF;

    IF NEW.club_id <> OLD.club_id OR NEW.player_id <> OLD.player_id THEN
        RAISE EXCEPTION 'A target cannot be moved to another club or player' USING ERRCODE = 'SB031';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status THEN
        SELECT * INTO v_rule FROM pipeline_transitions
         WHERE from_status = OLD.status AND to_status = NEW.status;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'A target cannot move from % to %', OLD.status, NEW.status
                USING ERRCODE = 'SB031',
                      HINT = coalesce('Allowed from ' || OLD.status || ': ' ||
                                      (SELECT string_agg(to_status::text, ', ' ORDER BY to_status)
                                       FROM pipeline_transitions WHERE from_status = OLD.status),
                                      OLD.status || ' is final');
        END IF;
        IF role_rank(app_role()) < role_rank(v_rule.min_role::text) THEN
            RAISE EXCEPTION 'Moving a target to % needs the % role', NEW.status, v_rule.min_role
                USING ERRCODE = 'SB032';
        END IF;
        NEW.status_changed_at := now();
    END IF;
    NEW.version := OLD.version + 1;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS t_target_rules ON targets;
CREATE TRIGGER t_target_rules BEFORE INSERT OR UPDATE ON targets
    FOR EACH ROW EXECUTE FUNCTION trg_target_rules();

-- SECURITY DEFINER: the application login has no INSERT privilege on target_events, so the
-- history can only be written here and cannot be forged or edited.
CREATE OR REPLACE FUNCTION trg_target_history() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' OR NEW.status IS DISTINCT FROM OLD.status THEN
        INSERT INTO target_events (target_id, from_status, to_status, changed_by)
        VALUES (NEW.target_id, CASE WHEN TG_OP = 'UPDATE' THEN OLD.status END, NEW.status,
                coalesce(app_user_id(), NEW.added_by));
    END IF;
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS t_target_history ON targets;
CREATE TRIGGER t_target_history AFTER INSERT OR UPDATE OF status ON targets
    FOR EACH ROW EXECUTE FUNCTION trg_target_history();

-- ============================================================================
-- 2. TRANSFER PLANS
-- ============================================================================
-- Next season's squad as the manager wants it: current players and signings placed in a
-- formation, plus the players who leave. Budget rule: signing fees minus sale fees must stay
-- within the transfer budget - selling raises money for buying.
CREATE TABLE IF NOT EXISTS transfer_plans (
    plan_id       INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id      INTEGER NOT NULL REFERENCES app_users ON DELETE CASCADE,
    club_id       INTEGER NOT NULL REFERENCES clubs ON DELETE CASCADE,
    name          TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60),
    formation_id  SMALLINT NOT NULL REFERENCES formations ON DELETE RESTRICT,
    budget_eur    eur NOT NULL CHECK (budget_eur <= 2000000000),
    is_shared     BOOLEAN NOT NULL DEFAULT TRUE,           -- visible to the club's verified staff
    notes         TEXT CHECK (length(notes) <= 1000),
    version       INTEGER NOT NULL DEFAULT 1,              -- optimistic concurrency control
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, name),
    UNIQUE (plan_id, formation_id)                         -- target of the composite FK below
);
CREATE INDEX IF NOT EXISTS ix_plans_club ON transfer_plans (club_id);

-- formation_id is functionally dependent on plan_id alone (a partial dependency on the key
-- (plan_id, slot_code), so this table is deliberately not in 2NF): the redundant copy lets the
-- composite foreign key fk_ps_slot prove the slot belongs to the plan's own formation, and
-- fk_ps_plan (plan_id, formation_id) ON UPDATE CASCADE keeps the copy equal, so it cannot drift.
-- Both are DEFERRABLE so change_plan_formation() can swap formation and slots in one
-- transaction, checked at COMMIT.
CREATE TABLE IF NOT EXISTS plan_slots (
    plan_id       INTEGER  NOT NULL,
    formation_id  SMALLINT NOT NULL,
    slot_code     TEXT     NOT NULL,
    player_id     INTEGER  NOT NULL REFERENCES players ON DELETE CASCADE,
    source        plan_source NOT NULL,          -- set by the trigger: own player or signing
    fee_eur       eur NOT NULL DEFAULT 0,        -- signing fee, fixed when he is added
    added_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (plan_id, slot_code),
    UNIQUE (plan_id, player_id),
    CHECK (source = 'signing' OR fee_eur = 0),   -- own players cost nothing
    CONSTRAINT fk_ps_plan FOREIGN KEY (plan_id, formation_id)
        REFERENCES transfer_plans (plan_id, formation_id) ON DELETE CASCADE ON UPDATE CASCADE
        DEFERRABLE INITIALLY IMMEDIATE,
    CONSTRAINT fk_ps_slot FOREIGN KEY (formation_id, slot_code)
        REFERENCES formation_slots (formation_id, slot_code) DEFERRABLE INITIALLY IMMEDIATE
);
CREATE INDEX IF NOT EXISTS ix_plan_slots_player ON plan_slots (player_id);

CREATE TABLE IF NOT EXISTS plan_departures (
    plan_id    INTEGER NOT NULL REFERENCES transfer_plans ON DELETE CASCADE,
    player_id  INTEGER NOT NULL REFERENCES players ON DELETE CASCADE,
    kind       departure_kind NOT NULL DEFAULT 'sell',
    fee_eur    eur NOT NULL DEFAULT 0,                 -- expected income
    added_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (plan_id, player_id),
    CHECK (kind <> 'release' OR fee_eur = 0)           -- releasing a player brings in nothing
);
CREATE INDEX IF NOT EXISTS ix_plan_departures_player ON plan_departures (player_id);

DROP TRIGGER IF EXISTS t_plans_touch ON transfer_plans;
CREATE TRIGGER t_plans_touch BEFORE UPDATE ON transfer_plans
    FOR EACH ROW EXECUTE FUNCTION trg_touch_updated_at();
DROP TRIGGER IF EXISTS t_audit_plans ON transfer_plans;
CREATE TRIGGER t_audit_plans AFTER INSERT OR UPDATE OR DELETE ON transfer_plans
    FOR EACH ROW EXECUTE FUNCTION trg_audit('plan_id');

-- Is this player one of the club's own (at the club, or out on loan from it)?
CREATE OR REPLACE FUNCTION is_club_player(p_club_id integer, p_player_id integer) RETURNS boolean
LANGUAGE sql STABLE AS $$
    SELECT coalesce(bool_or(current_club_id = p_club_id OR on_loan_from_club_id = p_club_id), false)
    FROM players WHERE player_id = p_player_id
$$;

-- Net spend of a plan: signing fees minus sale fees, ignoring the given slot (the one being
-- (re)filled), so a replacement is judged on the money the plan would then spend.
CREATE OR REPLACE FUNCTION plan_net_spend(p_plan_id integer, p_exclude_slot text DEFAULT NULL) RETURNS bigint
LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT sum(fee_eur) FROM plan_slots
                     WHERE plan_id = p_plan_id AND slot_code IS DISTINCT FROM p_exclude_slot), 0)
         - coalesce((SELECT sum(fee_eur) FROM plan_departures WHERE plan_id = p_plan_id), 0)
$$;

-- The rules are checked when a player is PLACED (insert, or a different player in the slot).
-- Re-seating the same player - only change_plan_formation() does that - re-checks fit only.
CREATE OR REPLACE FUNCTION trg_plan_slot_rules() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_plan     transfer_plans%ROWTYPE;
    v_player   players%ROWTYPE;
    v_role     text;
    v_net      bigint;
    v_reseat   boolean := TG_OP = 'UPDATE' AND NEW.player_id = OLD.player_id;
BEGIN
    IF v_reseat THEN
        NEW.source := OLD.source;                          -- price and origin never change
        NEW.fee_eur := OLD.fee_eur;
        IF NEW.slot_code LIKE '~%' THEN RETURN NEW; END IF; -- parked inside change_plan_formation()
    END IF;

    -- row lock on the plan serialises concurrent edits: two simultaneous signings cannot
    -- both pass the budget check
    SELECT * INTO v_plan FROM transfer_plans WHERE plan_id = NEW.plan_id FOR UPDATE;
    SELECT * INTO v_player FROM players WHERE player_id = NEW.player_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'Unknown player %', NEW.player_id USING ERRCODE = 'P0002'; END IF;

    SELECT fs.role_code INTO v_role FROM formation_slots fs
     WHERE fs.formation_id = NEW.formation_id AND fs.slot_code = NEW.slot_code;
    IF player_fit(v_role, NEW.player_id) IS NULL THEN
        RAISE EXCEPTION '% (%) cannot play as % in slot %', v_player.name,
              coalesce(v_player.position, v_player.position_group::text, 'unknown'), v_role, NEW.slot_code
            USING ERRCODE = 'SB001', HINT = 'Pick a player whose position fits this slot.';
    END IF;
    IF v_reseat THEN RETURN NEW; END IF;

    IF EXISTS (SELECT 1 FROM plan_departures d WHERE d.plan_id = NEW.plan_id AND d.player_id = NEW.player_id) THEN
        RAISE EXCEPTION '% is listed as leaving in this plan', v_player.name
            USING ERRCODE = 'SB006', HINT = 'Cancel the departure first.';
    END IF;

    IF is_club_player(v_plan.club_id, NEW.player_id) THEN
        NEW.source := 'squad';
        NEW.fee_eur := 0;
        RETURN NEW;
    END IF;

    IF v_player.date_of_death IS NOT NULL OR coalesce(v_player.market_value_eur, 0) = 0 THEN
        RAISE EXCEPTION '% is not available (no current market value)', v_player.name USING ERRCODE = 'SB005';
    END IF;
    NEW.source := 'signing';
    -- the fee: an explicit bid from the client, else the ceiling agreed in the club's
    -- pipeline, else his market value
    NEW.fee_eur := coalesce(nullif(NEW.fee_eur, 0),
                            (SELECT t.max_fee_eur FROM targets t
                              WHERE t.club_id = v_plan.club_id AND t.player_id = NEW.player_id),
                            v_player.market_value_eur);
    v_net := plan_net_spend(NEW.plan_id, NEW.slot_code)
           - CASE WHEN TG_OP = 'UPDATE' AND OLD.slot_code <> NEW.slot_code THEN OLD.fee_eur ELSE 0 END
           + NEW.fee_eur;
    IF v_net > v_plan.budget_eur THEN
        RAISE EXCEPTION 'Over budget: signing % for EUR % takes net spend to EUR % (budget EUR %)',
              v_player.name, to_char(NEW.fee_eur, 'FM999G999G999G999'),
              to_char(v_net, 'FM999G999G999G999'), to_char(v_plan.budget_eur, 'FM999G999G999G999')
            USING ERRCODE = 'SB003', HINT = 'Sell a player to raise money, or raise the budget.';
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS t_plan_slot_rules ON plan_slots;
CREATE TRIGGER t_plan_slot_rules BEFORE INSERT OR UPDATE ON plan_slots
    FOR EACH ROW EXECUTE FUNCTION trg_plan_slot_rules();

CREATE OR REPLACE FUNCTION trg_plan_departure_rules() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_plan    transfer_plans%ROWTYPE;
    v_player  players%ROWTYPE;
BEGIN
    SELECT * INTO v_plan FROM transfer_plans WHERE plan_id = NEW.plan_id FOR UPDATE;
    SELECT * INTO v_player FROM players WHERE player_id = NEW.player_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'Unknown player %', NEW.player_id USING ERRCODE = 'P0002'; END IF;
    IF TG_OP = 'INSERT' OR NEW.player_id <> OLD.player_id THEN
        IF NOT is_club_player(v_plan.club_id, NEW.player_id) THEN
            RAISE EXCEPTION '% is not one of the club''s players', v_player.name USING ERRCODE = 'SB007';
        END IF;
        IF EXISTS (SELECT 1 FROM plan_slots s WHERE s.plan_id = NEW.plan_id AND s.player_id = NEW.player_id) THEN
            RAISE EXCEPTION '% is in the plan''s lineup', v_player.name
                USING ERRCODE = 'SB006', HINT = 'Take him out of the lineup first.';
        END IF;
    END IF;
    IF NEW.kind = 'release' THEN NEW.fee_eur := 0; END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS t_plan_departure_rules ON plan_departures;
CREATE TRIGGER t_plan_departure_rules BEFORE INSERT OR UPDATE ON plan_departures
    FOR EACH ROW EXECUTE FUNCTION trg_plan_departure_rules();

-- Cancelling a sale, or lowering its fee, takes money out of the plan: it must still fit.
CREATE OR REPLACE FUNCTION trg_plan_departure_budget() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_budget  bigint;
    v_net     bigint;
BEGIN
    SELECT budget_eur INTO v_budget FROM transfer_plans WHERE plan_id = OLD.plan_id;
    IF NOT FOUND THEN RETURN NULL; END IF;                   -- the whole plan is being deleted
    v_net := plan_net_spend(OLD.plan_id);
    IF v_net > v_budget THEN
        RAISE EXCEPTION 'The plan''s signings need this sale: without it net spend would be EUR % (budget EUR %)',
              to_char(v_net, 'FM999G999G999G999'), to_char(v_budget, 'FM999G999G999G999')
            USING ERRCODE = 'SB003', HINT = 'Remove a signing first, or raise the budget.';
    END IF;
    RETURN NULL;
END $$;

DROP TRIGGER IF EXISTS t_plan_departure_budget ON plan_departures;
CREATE TRIGGER t_plan_departure_budget AFTER UPDATE OR DELETE ON plan_departures
    FOR EACH ROW EXECUTE FUNCTION trg_plan_departure_budget();

-- Bump the plan's version on every change to its lineup or departures (optimistic
-- concurrency). Transition tables are specific to their event, so each event needs its
-- own statement-level trigger.
CREATE OR REPLACE FUNCTION trg_plan_bump() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE transfer_plans SET version = version + 1
     WHERE plan_id IN (SELECT DISTINCT plan_id FROM changed_rows);
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION trg_plan_bump_upd() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    UPDATE transfer_plans SET version = version + 1
     WHERE plan_id IN (SELECT plan_id FROM old_rows UNION SELECT plan_id FROM new_rows);
    RETURN NULL;
END $$;

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['plan_slots', 'plan_departures'] LOOP
        EXECUTE format('DROP TRIGGER IF EXISTS t_bump_ins ON %I', t);
        EXECUTE format('CREATE TRIGGER t_bump_ins AFTER INSERT ON %I REFERENCING NEW TABLE AS changed_rows '
                       'FOR EACH STATEMENT EXECUTE FUNCTION trg_plan_bump()', t);
        EXECUTE format('DROP TRIGGER IF EXISTS t_bump_upd ON %I', t);
        EXECUTE format('CREATE TRIGGER t_bump_upd AFTER UPDATE ON %I REFERENCING OLD TABLE AS old_rows '
                       'NEW TABLE AS new_rows FOR EACH STATEMENT EXECUTE FUNCTION trg_plan_bump_upd()', t);
        EXECUTE format('DROP TRIGGER IF EXISTS t_bump_del ON %I', t);
        EXECUTE format('CREATE TRIGGER t_bump_del AFTER DELETE ON %I REFERENCING OLD TABLE AS changed_rows '
                       'FOR EACH STATEMENT EXECUTE FUNCTION trg_plan_bump()', t);
    END LOOP;
END $$;

-- Lowering the budget must not leave the plan overspent (raising it is always allowed).
CREATE OR REPLACE FUNCTION trg_plan_settings_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_net bigint;
BEGIN
    IF NEW.club_id <> OLD.club_id THEN
        RAISE EXCEPTION 'A plan belongs to one club' USING ERRCODE = 'SB004';
    END IF;
    IF NEW.budget_eur < OLD.budget_eur THEN
        v_net := plan_net_spend(NEW.plan_id);
        IF v_net > NEW.budget_eur THEN
            RAISE EXCEPTION 'Budget EUR % is below the plan''s net spend of EUR %',
                  to_char(NEW.budget_eur, 'FM999G999G999G999'), to_char(v_net, 'FM999G999G999G999')
                USING ERRCODE = 'SB004';
        END IF;
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS t_plan_settings_guard ON transfer_plans;
CREATE TRIGGER t_plan_settings_guard BEFORE UPDATE OF budget_eur, club_id ON transfer_plans
    FOR EACH ROW EXECUTE FUNCTION trg_plan_settings_guard();

-- What the plan gets wrong NOW. Placement is checked by the triggers, but the world moves on:
-- a squad player may since have been sold, a target may have retired, a position may have
-- been corrected. Those cases are listed (the plan is flagged), never silently changed.
CREATE OR REPLACE FUNCTION plan_violations(p_plan_id integer)
RETURNS TABLE (rule text, slot_code text, player_id integer, detail text)
LANGUAGE sql STABLE AS $$
    WITH pl AS (SELECT * FROM transfer_plans WHERE plan_id = p_plan_id),
    members AS (
        SELECT ps.slot_code, ps.player_id, ps.source, fs.role_code, p.name, p.position, p.position_group,
               p.date_of_death, p.market_value_eur, is_club_player(pl.club_id, p.player_id) AS at_club
        FROM plan_slots ps
        JOIN pl ON TRUE
        JOIN formation_slots fs ON fs.formation_id = ps.formation_id AND fs.slot_code = ps.slot_code
        JOIN players p ON p.player_id = ps.player_id
        WHERE ps.plan_id = p_plan_id
    )
    SELECT 'position', m.slot_code, m.player_id,
           format('%s (%s) no longer fits the %s slot', m.name,
                  coalesce(m.position, m.position_group::text, 'no position'), m.role_code)
    FROM members m WHERE player_fit(m.role_code, m.player_id) IS NULL
    UNION ALL
    SELECT 'left_club', m.slot_code, m.player_id, format('%s has left the club since he was planned in', m.name)
    FROM members m WHERE m.source = 'squad' AND NOT m.at_club
    UNION ALL
    SELECT 'unavailable', m.slot_code, m.player_id, format('%s is no longer available', m.name)
    FROM members m WHERE m.source = 'signing' AND (m.date_of_death IS NOT NULL OR coalesce(m.market_value_eur, 0) = 0)
    UNION ALL
    SELECT 'departure_gone', NULL, d.player_id, format('%s has already left the club', p.name)
    FROM plan_departures d JOIN players p USING (player_id) JOIN pl ON TRUE
    WHERE d.plan_id = p_plan_id AND NOT is_club_player(pl.club_id, d.player_id)
    ORDER BY 1, 2
$$;

-- One row per plan with the money and the shape of the squad
-- (security_invoker: row-level security on transfer_plans applies to whoever queries it).
CREATE OR REPLACE VIEW v_plan_overview WITH (security_invoker = true) AS
SELECT tp.plan_id, tp.owner_id, u.username::text AS owner, u.display_name AS owner_name,
       tp.club_id, c.name AS club, tp.name, tp.formation_id, f.code AS formation, tp.budget_eur,
       tp.is_shared, tp.notes, tp.version, tp.created_at, tp.updated_at,
       coalesce(sl.players, 0)                       AS players,
       coalesce(sl.starters, 0)                      AS starters,
       coalesce(sl.signings, 0)                      AS signings,
       coalesce(sl.spend, 0)::bigint                 AS signing_spend_eur,
       coalesce(dp.departures, 0)                    AS departures,
       coalesce(dp.income, 0)::bigint                AS sales_income_eur,
       (coalesce(sl.spend, 0) - coalesce(dp.income, 0))::bigint                 AS net_spend_eur,
       (tp.budget_eur - coalesce(sl.spend, 0) + coalesce(dp.income, 0))::bigint AS remaining_eur,
       sl.avg_age_xi, sl.avg_rating_xi, coalesce(sl.xi_value, 0)::bigint AS xi_value_eur,
       (SELECT count(*) FROM plan_violations(tp.plan_id))::int AS violations
FROM transfer_plans tp
JOIN app_users u  ON u.user_id = tp.owner_id
JOIN clubs c      ON c.club_id = tp.club_id
JOIN formations f ON f.formation_id = tp.formation_id
LEFT JOIN LATERAL (
    SELECT count(*)::int                                              AS players,
           (count(*) FILTER (WHERE fs.is_starter))::int               AS starters,
           (count(*) FILTER (WHERE ps.source = 'signing'))::int       AS signings,
           sum(ps.fee_eur)                                            AS spend,
           round(avg(age_at(p.date_of_birth)) FILTER (WHERE fs.is_starter), 1) AS avg_age_xi,
           round(avg(r.rating) FILTER (WHERE fs.is_starter), 1)       AS avg_rating_xi,
           sum(p.market_value_eur) FILTER (WHERE fs.is_starter)       AS xi_value
    FROM plan_slots ps
    JOIN formation_slots fs ON fs.formation_id = ps.formation_id AND fs.slot_code = ps.slot_code
    JOIN players p ON p.player_id = ps.player_id
    LEFT JOIN mv_player_ratings r ON r.player_id = ps.player_id
    WHERE ps.plan_id = tp.plan_id
) sl ON TRUE
LEFT JOIN LATERAL (
    SELECT count(*)::int AS departures, sum(d.fee_eur) AS income
    FROM plan_departures d WHERE d.plan_id = tp.plan_id
) dp ON TRUE;

-- ------------------------------------------------ formation change (deferred FKs)
CREATE OR REPLACE FUNCTION change_plan_formation(p_plan_id integer, p_formation_id smallint)
RETURNS integer               -- number of players that no longer fit anywhere and were taken out
LANGUAGE plpgsql AS $$
DECLARE
    r          record;
    v_released integer := 0;
BEGIN
    -- both composite FKs are DEFERRABLE: check them at COMMIT, not per statement
    SET CONSTRAINTS fk_ps_plan, fk_ps_slot DEFERRED;
    PERFORM 1 FROM transfer_plans WHERE plan_id = p_plan_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'plan % not found', p_plan_id USING ERRCODE = 'P0002'; END IF;

    -- 1) park every player in a temporary slot code
    UPDATE plan_slots SET slot_code = '~' || slot_code WHERE plan_id = p_plan_id;
    -- 2) switch formation; ON UPDATE CASCADE rewrites plan_slots.formation_id
    UPDATE transfer_plans SET formation_id = p_formation_id WHERE plan_id = p_plan_id;
    -- 3) re-seat with a greedy assignment over all (player, slot) pairs: starters stay
    --    starters, then best positional fit, then best rating
    FOR r IN
        SELECT ps.player_id, fs.slot_code AS new_code
        FROM plan_slots ps
        JOIN players p           ON p.player_id = ps.player_id
        JOIN formation_slots fs  ON fs.formation_id = p_formation_id
        JOIN position_fit pf     ON pf.role_code = fs.role_code
                                AND pf.position = coalesce(p.position, p.position_group::text)
        LEFT JOIN mv_player_ratings mr ON mr.player_id = ps.player_id
        WHERE ps.plan_id = p_plan_id
        ORDER BY ((substr(ps.slot_code, 2) NOT LIKE 'SUB%') = fs.is_starter) DESC,
                 fs.is_starter DESC, pf.fit DESC, mr.rating DESC NULLS LAST, fs.sort_order
    LOOP
        CONTINUE WHEN EXISTS (SELECT 1 FROM plan_slots x WHERE x.plan_id = p_plan_id
                              AND (x.slot_code = r.new_code
                                   OR (x.player_id = r.player_id AND x.slot_code NOT LIKE '~%')));
        UPDATE plan_slots SET slot_code = r.new_code WHERE plan_id = p_plan_id AND player_id = r.player_id;
    END LOOP;
    -- anyone still parked could not be placed anywhere
    DELETE FROM plan_slots WHERE plan_id = p_plan_id AND slot_code LIKE '~%';
    GET DIAGNOSTICS v_released = ROW_COUNT;
    RETURN v_released;
END $$;

-- ------------------------------------------- start a plan from the current squad
-- Fills the plan's empty slots with the club's own players (not leaving): greedy over all
-- (player, slot) pairs by starter slot first, then positional fit, then rating. Every INSERT
-- still goes through t_plan_slot_rules, so the result is valid by construction.
CREATE OR REPLACE FUNCTION autopick_plan(p_plan_id integer, p_include_bench boolean DEFAULT TRUE)
RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    v_plan    transfer_plans%ROWTYPE;
    r         record;
    v_filled  integer := 0;
BEGIN
    SELECT * INTO v_plan FROM transfer_plans WHERE plan_id = p_plan_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'plan % not found', p_plan_id USING ERRCODE = 'P0002'; END IF;
    FOR r IN
        SELECT p.player_id, fs.slot_code
        FROM players p
        JOIN mv_player_ratings mr ON mr.player_id = p.player_id
        JOIN formation_slots fs   ON fs.formation_id = v_plan.formation_id AND (fs.is_starter OR p_include_bench)
        JOIN position_fit pf      ON pf.role_code = fs.role_code AND pf.position = mr.pos_key
        WHERE p.current_club_id = v_plan.club_id
          AND p.date_of_death IS NULL
          AND NOT EXISTS (SELECT 1 FROM plan_departures d WHERE d.plan_id = p_plan_id AND d.player_id = p.player_id)
        ORDER BY fs.is_starter DESC,
                 -- a natural fit beats a better-rated makeshift option by up to 10 rating points
                 mr.rating + (pf.fit - 100) / 5.0 DESC, pf.fit DESC, fs.sort_order
    LOOP
        CONTINUE WHEN EXISTS (SELECT 1 FROM plan_slots x WHERE x.plan_id = p_plan_id
                              AND (x.slot_code = r.slot_code OR x.player_id = r.player_id));
        INSERT INTO plan_slots (plan_id, formation_id, slot_code, player_id)
        VALUES (p_plan_id, v_plan.formation_id, r.slot_code, r.player_id);
        v_filled := v_filled + 1;
    END LOOP;
    RETURN v_filled;
END $$;

-- ------------------------------------------------------ candidates for a slot
-- Three pools, best first in each: the club's own players, the club's pipeline targets, and the
-- whole market within the money the plan has left. Market candidates come from a LATERAL top-N
-- per eligible position on the index (pos_key, rating DESC), merged - the exact global top-N
-- while each branch reads only a few index rows.
CREATE OR REPLACE FUNCTION suggest_for_plan_slot(
    p_plan_id integer, p_slot text, p_limit integer DEFAULT 10,
    p_search text DEFAULT NULL, p_max_age integer DEFAULT NULL, p_max_fee bigint DEFAULT NULL)
RETURNS TABLE (pool text, player_id integer, name text, "position" text, club text, age integer,
               market_value_eur bigint, ai_value_eur bigint, value_verdict text, rating smallint,
               fit smallint, fee_eur bigint, pipeline_status target_status)
LANGUAGE sql STABLE AS $$
    WITH pl AS (SELECT * FROM transfer_plans WHERE plan_id = p_plan_id),
    slot AS (SELECT fs.* FROM formation_slots fs JOIN pl ON fs.formation_id = pl.formation_id
             WHERE fs.slot_code = p_slot),
    -- everyone already in the plan (including this slot's occupant) or leaving
    taken AS (SELECT ps.player_id FROM plan_slots ps WHERE ps.plan_id = p_plan_id
              UNION SELECT d.player_id FROM plan_departures d WHERE d.plan_id = p_plan_id),
    money AS (SELECT (SELECT budget_eur FROM pl) - plan_net_spend(p_plan_id, p_slot) AS eur),
    own AS (
        SELECT 'squad'::text AS pool, p.player_id, pf.fit, r.rating, 0::bigint AS fee
        FROM players p
        JOIN pl ON TRUE
        JOIN mv_player_ratings r ON r.player_id = p.player_id
        JOIN slot ON TRUE
        JOIN position_fit pf ON pf.role_code = slot.role_code AND pf.position = r.pos_key
        WHERE (p.current_club_id = pl.club_id OR p.on_loan_from_club_id = pl.club_id)
          AND p.player_id NOT IN (SELECT player_id FROM taken)
    ),
    shortlist AS (
        SELECT 'shortlist'::text, p.player_id, pf.fit, r.rating,
               coalesce(t.max_fee_eur, p.market_value_eur)::bigint
        FROM targets t
        JOIN pl ON t.club_id = pl.club_id
        JOIN players p ON p.player_id = t.player_id
        JOIN mv_player_ratings r ON r.player_id = p.player_id
        JOIN slot ON TRUE
        JOIN position_fit pf ON pf.role_code = slot.role_code AND pf.position = r.pos_key
        WHERE t.status NOT IN ('rejected', 'signed')
          AND p.player_id NOT IN (SELECT player_id FROM taken)
    ),
    market AS (
        SELECT 'market'::text, x.player_id, pf.fit, x.rating, x.market_value_eur
        FROM slot
        JOIN position_fit pf ON pf.role_code = slot.role_code
        CROSS JOIN LATERAL (
            SELECT r.player_id, r.rating, p.market_value_eur
            FROM mv_player_ratings r
            JOIN players p ON p.player_id = r.player_id
            LEFT JOIN clubs c ON c.club_id = p.current_club_id
            WHERE r.pos_key = pf.position
              AND p.market_value_eur <= (SELECT eur FROM money)
              AND (p_max_fee IS NULL OR p.market_value_eur <= p_max_fee)
              AND p.player_id NOT IN (SELECT player_id FROM taken)
              AND p.current_club_id IS DISTINCT FROM (SELECT club_id FROM pl)
              AND p.on_loan_from_club_id IS DISTINCT FROM (SELECT club_id FROM pl)
              AND coalesce(c.name, '') NOT ILIKE 'retired%'
              AND (p_search IS NULL OR p.search_text LIKE '%' || lower(f_unaccent(p_search)) || '%')
              AND (p_max_age IS NULL OR p.date_of_birth > data_as_of() - make_interval(years => p_max_age + 1))
            ORDER BY r.rating DESC, p.market_value_eur ASC
            LIMIT p_limit
        ) x
    ),
    pools AS (
        SELECT u.*, row_number() OVER (PARTITION BY u.pool ORDER BY u.rating * u.fit DESC, u.fee) AS rn
        FROM (SELECT * FROM own UNION ALL SELECT * FROM shortlist UNION ALL SELECT * FROM market) u
    )
    SELECT pools.pool, p.player_id, p.name, coalesce(p.position, p.position_group::text), c.name,
           age_at(p.date_of_birth), p.market_value_eur, g.predicted_eur, g.verdict, pools.rating,
           pools.fit, pools.fee, t.status
    FROM pools
    JOIN players p ON p.player_id = pools.player_id
    LEFT JOIN clubs c ON c.club_id = p.current_club_id
    LEFT JOIN v_value_gap g ON g.player_id = p.player_id
    LEFT JOIN targets t ON t.club_id = (SELECT club_id FROM pl) AND t.player_id = p.player_id
    WHERE pools.rn <= p_limit
    ORDER BY CASE pools.pool WHEN 'squad' THEN 1 WHEN 'shortlist' THEN 2 ELSE 3 END, pools.rn
$$;

-- ============================================================================
-- 3. SQUAD AUDIT
-- ============================================================================
-- Every player under contract with the club (including those it has loaned out), with what a
-- manager weighs: age, contract, last season's playing time, value against the AI estimate,
-- fitness and value trend, plus plain-language flags.
CREATE OR REPLACE FUNCTION club_squad(p_club_id integer)
RETURNS TABLE (player_id integer, name text, "position" text, position_group position_group, age integer,
               nationality text, image_url text, rating smallint, market_value_eur bigint, ai_value_eur bigint,
               ai_low_eur bigint, ai_high_eur bigint, value_verdict text, contract_expires date,
               contract_months integer, apps_last integer, starts_last integer, ga_last integer,
               squad_role text, injuries_3y integer, days_missed_3y integer, currently_injured boolean,
               eur_per_month numeric, loaned_out_to text, on_loan_from text, flags text[])
LANGUAGE sql STABLE AS $$
    WITH squad AS (
        SELECT p.* FROM players p
        WHERE (p.current_club_id = p_club_id OR p.on_loan_from_club_id = p_club_id)
          AND p.date_of_death IS NULL AND p.market_value_eur > 0
    ),
    last AS (                                   -- last completed season, all competitions
        SELECT s.player_id, sum(s.apps)::int AS apps, sum(s.apps - s.subbed_on)::int AS starts,
               sum(s.goals + s.assists)::int AS ga
        FROM player_season_stats s
        WHERE s.player_id IN (SELECT player_id FROM squad) AND s.season_start = last_season()
        GROUP BY s.player_id
    )
    SELECT p.player_id, p.name, coalesce(p.position, p.position_group::text), p.position_group,
           age_at(p.date_of_birth), co.name, p.image_url, r.rating, p.market_value_eur,
           g.predicted_eur, g.low_eur, g.high_eur, g.verdict, p.contract_expires,
           (((p.contract_expires - data_as_of()) / 30.44))::int,
           coalesce(l.apps, 0), coalesce(l.starts, 0), coalesce(l.ga, 0),
           CASE WHEN coalesce(l.starts, 0) >= 22 THEN 'key player'
                WHEN coalesce(l.starts, 0) >= 10 THEN 'rotation'
                WHEN coalesce(l.apps, 0)   >= 5  THEN 'squad player'
                ELSE 'fringe' END,
           coalesce(ip.injuries_3y, 0), coalesce(ip.days_missed_3y, 0), coalesce(ip.currently_injured, false),
           m.eur_per_month,
           CASE WHEN p.on_loan_from_club_id = p_club_id THEN cur.name END,
           CASE WHEN p.current_club_id = p_club_id AND p.on_loan_from_club_id IS NOT NULL THEN lf.name END,
           array_remove(ARRAY[
               CASE WHEN p.contract_expires <= data_as_of() + INTERVAL '12 months' THEN 'contract ends within 12 months' END,
               CASE WHEN age_at(p.date_of_birth) >= 31 THEN 'aged 31+' END,
               CASE WHEN coalesce(ip.days_missed_3y, 0) >= 150 THEN 'injury-prone (150+ days out in 3 years)' END,
               CASE WHEN ip.currently_injured THEN 'currently injured' END,
               CASE WHEN g.verdict = 'overvalued' AND age_at(p.date_of_birth) >= 26
                    THEN 'sell-high: market price above the AI range' END,
               CASE WHEN g.verdict = 'undervalued' THEN 'market price below the AI range' END,
               CASE WHEN coalesce(l.apps, 0) < 5 AND age_at(p.date_of_birth) >= 23
                         AND p.on_loan_from_club_id IS DISTINCT FROM p_club_id THEN 'barely played last season' END,
               CASE WHEN m.eur_per_month < -150000 THEN 'value falling' END
           ], NULL)
    FROM squad p
    LEFT JOIN last l                ON l.player_id = p.player_id
    LEFT JOIN mv_player_ratings r   ON r.player_id = p.player_id
    LEFT JOIN v_value_gap g         ON g.player_id = p.player_id
    LEFT JOIN v_injury_profile ip   ON ip.player_id = p.player_id
    LEFT JOIN mv_value_momentum m   ON m.player_id = p.player_id
    LEFT JOIN player_citizenships pc ON pc.player_id = p.player_id AND pc.is_primary
    LEFT JOIN countries co          ON co.country_id = pc.country_id
    LEFT JOIN clubs cur             ON cur.club_id = p.current_club_id
    LEFT JOIN clubs lf              ON lf.club_id = p.on_loan_from_club_id
    ORDER BY p.position_group, r.rating DESC NULLS LAST
$$;

-- ============================================================================
-- 4. NEEDS ANALYSIS
-- ============================================================================
-- For each role: how deep and how good the club is there, measured against the clubs of its
-- own league. The benchmark is the 75th percentile of the league's best-in-role ratings (the
-- level of a top-quarter side). The need score (0-100) adds up five explainable parts:
--   quality gap to the benchmark (40)   thin cover (25)   ageing starters (15)
--   expiring contracts (10)             injury record (10)
CREATE OR REPLACE FUNCTION club_needs(p_club_id integer)
RETURNS TABLE (role_code text, label text, depth integer, best_player_id integer, best_name text,
               best_rating smallint, second_rating smallint, top2_age numeric, expiring integer,
               injury_days integer, benchmark smallint, need_score integer, reasons text[])
LANGUAGE sql STABLE AS $$
    WITH club AS (SELECT league_id FROM clubs WHERE club_id = p_club_id),
    -- every first-team player of every club in the same league, ranked inside his club per role
    league_fit AS (
        SELECT p.current_club_id AS club_id, pf.role_code, p.player_id, p.name, r.rating, pf.fit,
               age_at(p.date_of_birth) AS age, p.contract_expires,
               row_number() OVER (PARTITION BY p.current_club_id, pf.role_code
                                  ORDER BY r.rating DESC, pf.fit DESC, p.player_id) AS rk
        FROM players p
        JOIN clubs lc            ON lc.club_id = p.current_club_id AND NOT lc.is_pseudo
        JOIN mv_player_ratings r ON r.player_id = p.player_id
        JOIN position_fit pf     ON pf.position = r.pos_key AND pf.fit >= 85
                                AND pf.role_code = ANY (need_roles())
        WHERE lc.club_id = p_club_id
           OR lc.league_id = (SELECT league_id FROM club)
    ),
    bench AS (
        SELECT lf.role_code, percentile_disc(0.75) WITHIN GROUP (ORDER BY lf.rating) AS benchmark
        FROM league_fit lf WHERE lf.rk = 1 AND lf.club_id <> p_club_id
        GROUP BY lf.role_code
    ),
    mine AS (
        SELECT lf.role_code, count(*)::int AS depth,
               max(lf.player_id) FILTER (WHERE lf.rk = 1)       AS best_player_id,
               max(lf.name) FILTER (WHERE lf.rk = 1)            AS best_name,
               max(lf.rating) FILTER (WHERE lf.rk = 1)          AS best_rating,
               max(lf.rating) FILTER (WHERE lf.rk = 2)          AS second_rating,
               round(avg(lf.age) FILTER (WHERE lf.rk <= 2), 1)  AS top2_age,
               (count(*) FILTER (WHERE lf.rk <= 2
                   AND lf.contract_expires <= data_as_of() + INTERVAL '12 months'))::int AS expiring,
               coalesce(sum(ip.days_missed_3y) FILTER (WHERE lf.rk <= 2), 0)::int AS injury_days
        FROM league_fit lf
        LEFT JOIN v_injury_profile ip ON ip.player_id = lf.player_id
        WHERE lf.club_id = p_club_id
        GROUP BY lf.role_code
    ),
    scored AS (
        SELECT sr.role_code, sr.label, coalesce(m.depth, 0) AS depth, m.best_player_id, m.best_name,
               m.best_rating, m.second_rating, m.top2_age, coalesce(m.expiring, 0) AS expiring,
               coalesce(m.injury_days, 0) AS injury_days, b.benchmark,
               -- the five parts, each already scaled to its maximum
               40 * least(1, greatest(0, (coalesce(b.benchmark, m.best_rating, 0) - coalesce(m.best_rating, 40)) / 10.0)) AS q,
               CASE coalesce(m.depth, 0) WHEN 0 THEN 25 WHEN 1 THEN 15 ELSE 0 END                         AS d,
               15 * least(1, greatest(0, (coalesce(m.top2_age, 0) - 29) / 5.0))                           AS a,
               5 * coalesce(m.expiring, 0)                                                                AS c,
               10 * least(1, coalesce(m.injury_days, 0) / 240.0)                                          AS i
        FROM slot_roles sr
        LEFT JOIN mine m  ON m.role_code = sr.role_code
        LEFT JOIN bench b ON b.role_code = sr.role_code
        WHERE sr.role_code = ANY (need_roles())
    )
    SELECT role_code, label, depth, best_player_id, best_name, best_rating, second_rating, top2_age,
           expiring, injury_days, benchmark::smallint, round(q + d + a + c + i)::int,
           array_remove(ARRAY[
               CASE WHEN q >= 8 THEN format('best option rated %s; a top-quarter side in the league has %s',
                                            coalesce(best_rating::text, 'nobody'), benchmark) END,
               CASE WHEN depth = 0 THEN 'no natural option in the squad'
                    WHEN depth = 1 THEN 'only one natural option - no cover' END,
               CASE WHEN a >= 3 THEN format('first-choice options average %s years', top2_age) END,
               CASE WHEN expiring > 0 THEN format('%s of the top two out of contract within a year', expiring) END,
               CASE WHEN i >= 3 THEN format('top two missed %s days injured in 3 years', injury_days) END
           ], NULL)
    FROM scored
    ORDER BY round(q + d + a + c + i) DESC, role_code
$$;

-- ============================================================================
-- 5. TARGET FINDER
-- ============================================================================
-- Candidates for one role, scored 0-100 on six components the manager can weight:
--   quality       his rating                            upgrade   how much better than my best there
--   value         AI fair value vs market price         youth     years before decline / resale value
--   availability  injury record (halved if injured now) contract  leverage: a short contract is cheaper
-- Every component is returned so the UI can show WHY a player ranks where he does.
CREATE OR REPLACE FUNCTION recruitment_targets(
    p_club_id integer, p_role text,
    p_max_fee bigint DEFAULT NULL, p_min_age integer DEFAULT NULL, p_max_age integer DEFAULT NULL,
    p_max_tier integer DEFAULT NULL, p_league text DEFAULT NULL, p_expiring_only boolean DEFAULT FALSE,
    p_undervalued_only boolean DEFAULT FALSE,
    p_w_quality numeric DEFAULT 30, p_w_upgrade numeric DEFAULT 20, p_w_value numeric DEFAULT 20,
    p_w_youth numeric DEFAULT 10, p_w_availability numeric DEFAULT 10, p_w_contract numeric DEFAULT 10,
    p_limit integer DEFAULT 25)
RETURNS TABLE (player_id integer, name text, "position" text, age integer, club_id integer, club text,
               league text, league_tier smallint, nationality text, image_url text, market_value_eur bigint,
               ai_value_eur bigint, ai_low_eur bigint, ai_high_eur bigint, value_verdict text, rating smallint,
               fit smallint, contract_expires date, contract_months integer, days_missed_3y integer,
               currently_injured boolean, recent_apps integer, recent_ga integer,
               c_quality numeric, c_upgrade numeric, c_value numeric, c_youth numeric,
               c_availability numeric, c_contract numeric, score numeric, pipeline_status target_status)
LANGUAGE sql STABLE AS $$
    WITH my_best AS (                       -- the club's best natural option in the role today
        SELECT max(r.rating) AS rating
        FROM players p
        JOIN mv_player_ratings r ON r.player_id = p.player_id
        JOIN position_fit pf ON pf.position = r.pos_key AND pf.role_code = p_role AND pf.fit >= 85
        WHERE p.current_club_id = p_club_id
    ),
    cand AS (
        SELECT p.player_id, p.name, coalesce(p.position, p.position_group::text) AS pos,
               age_at(p.date_of_birth) AS age, c.club_id, c.name AS club, l.name AS league, l.tier,
               p.image_url, p.market_value_eur, g.predicted_eur, g.low_eur, g.high_eur, g.verdict,
               r.rating, pf.fit, p.contract_expires,
               ((p.contract_expires - data_as_of()) / 30.44)::int AS months,
               coalesce(ip.days_missed_3y, 0) AS days, coalesce(ip.currently_injured, false) AS injured,
               coalesce(r.apps, 0)::int AS apps, (coalesce(r.goals, 0) + coalesce(r.assists, 0))::int AS ga
        FROM mv_player_ratings r
        JOIN position_fit pf    ON pf.position = r.pos_key AND pf.role_code = p_role AND pf.fit >= 80
        JOIN players p          ON p.player_id = r.player_id
        LEFT JOIN clubs c       ON c.club_id = p.current_club_id
        LEFT JOIN competitions l ON l.competition_id = c.league_id
        LEFT JOIN v_value_gap g ON g.player_id = p.player_id
        LEFT JOIN v_injury_profile ip ON ip.player_id = p.player_id
        WHERE p.date_of_death IS NULL
          AND p.current_club_id IS DISTINCT FROM p_club_id
          AND p.on_loan_from_club_id IS DISTINCT FROM p_club_id
          AND coalesce(c.name, '') NOT ILIKE 'retired%'
          AND (p_max_fee  IS NULL OR p.market_value_eur <= p_max_fee)
          AND (p_min_age  IS NULL OR p.date_of_birth <= data_as_of() - make_interval(years => p_min_age))
          AND (p_max_age  IS NULL OR p.date_of_birth >  data_as_of() - make_interval(years => p_max_age + 1))
          AND (p_max_tier IS NULL OR l.tier <= p_max_tier)
          AND (p_league   IS NULL OR c.league_id = p_league)
          AND (NOT p_expiring_only OR p.contract_expires <= data_as_of() + INTERVAL '12 months')
          AND (NOT p_undervalued_only OR g.verdict = 'undervalued')
    ),
    comp AS (
        SELECT cand.*,
               least(1, greatest(0, (rating - 50) / 45.0))                                       AS cq,
               CASE WHEN (SELECT rating FROM my_best) IS NULL THEN 1
                    ELSE least(1, greatest(0, (rating - (SELECT rating FROM my_best) + 6) / 14.0)) END AS cu,
               CASE WHEN predicted_eur IS NULL THEN 0.5
                    ELSE least(1, greatest(0, (ln(predicted_eur::numeric / market_value_eur) + 0.7) / 1.4)) END AS cv,
               least(1, greatest(0, (32 - age) / 12.0))                                          AS cy,
               (1 - least(1, days / 240.0)) * CASE WHEN injured THEN 0.5 ELSE 1 END              AS ca,
               CASE WHEN months IS NULL THEN 0.4 WHEN months <= 6 THEN 1 WHEN months <= 12 THEN 0.85
                    WHEN months <= 24 THEN 0.55 ELSE 0.25 END                                    AS cc
        FROM cand
    )
    SELECT comp.player_id, comp.name, comp.pos, comp.age, comp.club_id, comp.club, comp.league, comp.tier,
           co.name, comp.image_url, comp.market_value_eur, comp.predicted_eur, comp.low_eur, comp.high_eur,
           comp.verdict, comp.rating, comp.fit, comp.contract_expires, comp.months, comp.days, comp.injured,
           comp.apps, comp.ga,
           round(cq, 3), round(cu, 3), round(cv, 3), round(cy, 3), round(ca, 3), round(cc, 3),
           round(100 * (p_w_quality * cq + p_w_upgrade * cu + p_w_value * cv + p_w_youth * cy
                        + p_w_availability * ca + p_w_contract * cc)
                 / nullif(p_w_quality + p_w_upgrade + p_w_value + p_w_youth + p_w_availability + p_w_contract, 0), 1),
           t.status
    FROM comp
    LEFT JOIN player_citizenships pc ON pc.player_id = comp.player_id AND pc.is_primary
    LEFT JOIN countries co ON co.country_id = pc.country_id
    LEFT JOIN targets t ON t.club_id = p_club_id AND t.player_id = comp.player_id
    ORDER BY 30 DESC NULLS LAST, comp.rating DESC, comp.player_id
    LIMIT least(p_limit, 100)
$$;
