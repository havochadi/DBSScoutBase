-- =============================================================================
-- Scoutbase | 02 - tables (keys, CHECK and UNIQUE constraints)
-- Foreign keys are added in 03_foreign_keys.sql *after* the bulk COPY, which
-- validates them in one pass instead of row-by-row (much faster loading).
-- =============================================================================

-- ------------------------------------------------------------ reference data
CREATE TABLE IF NOT EXISTS app_settings (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS countries (
    country_id  SMALLINT PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    sb_name     TEXT UNIQUE                      -- StatsBomb spelling (for data linking)
);

CREATE TABLE IF NOT EXISTS competitions (
    competition_id  VARCHAR(12) PRIMARY KEY,     -- Transfermarkt code, e.g. 'GB1'
    name            TEXT NOT NULL,
    kind            competition_kind NOT NULL DEFAULT 'other',
    country_id      SMALLINT,                    -- FK -> countries
    tier            SMALLINT CHECK (tier BETWEEN 1 AND 12),
    CHECK (kind = 'league' OR tier IS NULL)      -- only leagues have a pyramid tier
);

CREATE TABLE IF NOT EXISTS clubs (
    club_id     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    short_name  TEXT,
    slug        TEXT,
    country_id  SMALLINT,                        -- FK -> countries
    league_id   VARCHAR(12),                     -- FK -> competitions (current domestic league)
    logo_url    TEXT,
    is_pseudo   BOOLEAN NOT NULL DEFAULT FALSE   -- 'Retired', 'Without Club', ...
);

-- many-to-many self relationship: parent club -> reserve / youth sides
CREATE TABLE IF NOT EXISTS club_affiliations (
    parent_club_id  INTEGER NOT NULL,
    child_club_id   INTEGER NOT NULL,
    PRIMARY KEY (parent_club_id, child_club_id),
    CHECK (parent_club_id <> child_club_id)
);

CREATE TABLE IF NOT EXISTS agents (
    agent_id  INTEGER PRIMARY KEY,
    name      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS players (
    player_id             INTEGER PRIMARY KEY,
    name                  TEXT NOT NULL CHECK (length(btrim(name)) > 0),
    full_name             TEXT,
    slug                  TEXT,
    date_of_birth         DATE CHECK (date_of_birth BETWEEN DATE '1900-01-01' AND DATE '2015-12-31'),
    place_of_birth        TEXT,
    birth_country_id      SMALLINT,              -- FK -> countries
    height_cm             SMALLINT CHECK (height_cm BETWEEN 140 AND 215),
    foot                  foot_type,
    position_group        position_group,
    position              TEXT,                  -- detailed role, e.g. 'Centre-Back'
    current_club_id       INTEGER,               -- FK -> clubs
    on_loan_from_club_id  INTEGER,               -- FK -> clubs
    joined_on             DATE,
    contract_expires      DATE,
    agent_id              INTEGER,               -- FK -> agents
    outfitter             TEXT,
    image_url             TEXT,
    is_eu                 BOOLEAN,
    date_of_death         DATE,
    market_value_eur      eur,                   -- latest valuation (kept in sync by trigger)
    market_value_date     DATE,
    peak_value_eur        eur,
    -- accent/case-insensitive search key, maintained automatically
    search_text           TEXT GENERATED ALWAYS AS
                          (lower(f_unaccent(coalesce(name, '') || ' ' || coalesce(full_name, '')))) STORED,
    created_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (date_of_death IS NULL OR date_of_death > date_of_birth),
    CHECK (contract_expires IS NULL OR joined_on IS NULL OR contract_expires >= joined_on),
    CHECK (on_loan_from_club_id IS NULL OR on_loan_from_club_id <> current_club_id),
    CHECK (peak_value_eur IS NULL OR market_value_eur IS NULL OR peak_value_eur >= market_value_eur)
);

-- ids for players created inside the app (Transfermarkt ids stay below 2 million)
CREATE SEQUENCE IF NOT EXISTS app_player_id_seq START 5000000;

-- many-to-many: players <-> countries (dual nationals)
CREATE TABLE IF NOT EXISTS player_citizenships (
    player_id   INTEGER  NOT NULL,
    country_id  SMALLINT NOT NULL,
    is_primary  BOOLEAN  NOT NULL DEFAULT FALSE,
    PRIMARY KEY (player_id, country_id)
);
-- at most ONE primary nationality per player (partial unique index)
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_primary_citizenship
    ON player_citizenships (player_id) WHERE is_primary;

-- one-to-many, range-partitioned by date (partition pruning for time-window queries)
CREATE TABLE IF NOT EXISTS market_valuations (
    player_id       INTEGER NOT NULL,
    valuation_date  DATE    NOT NULL,
    value_eur       eur     NOT NULL,
    PRIMARY KEY (player_id, valuation_date)
) PARTITION BY RANGE (valuation_date);
CREATE TABLE IF NOT EXISTS market_valuations_p2000 PARTITION OF market_valuations FOR VALUES FROM ('2000-01-01') TO ('2010-01-01');
CREATE TABLE IF NOT EXISTS market_valuations_p2010 PARTITION OF market_valuations FOR VALUES FROM ('2010-01-01') TO ('2015-01-01');
CREATE TABLE IF NOT EXISTS market_valuations_p2015 PARTITION OF market_valuations FOR VALUES FROM ('2015-01-01') TO ('2020-01-01');
CREATE TABLE IF NOT EXISTS market_valuations_p2020 PARTITION OF market_valuations FOR VALUES FROM ('2020-01-01') TO ('2025-01-01');
CREATE TABLE IF NOT EXISTS market_valuations_p2025 PARTITION OF market_valuations FOR VALUES FROM ('2025-01-01') TO ('2030-01-01');
CREATE TABLE IF NOT EXISTS market_valuations_pdefault PARTITION OF market_valuations DEFAULT;

-- players <-> clubs (associative entity with its own attributes)
CREATE TABLE IF NOT EXISTS transfers (
    transfer_id       BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    player_id         INTEGER NOT NULL,
    season_start      season_year NOT NULL,
    transfer_date     DATE NOT NULL CHECK (transfer_date BETWEEN DATE '1950-01-01' AND DATE '2030-12-31'),
    from_club_id      INTEGER NOT NULL,
    to_club_id        INTEGER NOT NULL,
    kind              transfer_kind NOT NULL DEFAULT 'Transfer',
    fee_eur           eur,                       -- 0 = free / not disclosed
    market_value_eur  eur,                       -- player's valuation at the time
    recorded_by       INTEGER,                   -- FK -> app_users (transfers entered in-app)
    recorded_at       TIMESTAMPTZ,
    CHECK (from_club_id <> to_club_id),
    CHECK (kind <> 'Loan' OR coalesce(fee_eur, 0) <= 50000000),   -- sanity: loan fees are capped
    UNIQUE (player_id, transfer_date, from_club_id, to_club_id)
);

-- Where each player was, over time (derived from transfers with LEAD()).
-- Range type + GiST exclusion constraint: a player can never be at two clubs at once.
-- Source precedence (see load_postgres.reconcile_spells and v_club_reconciliation):
-- recorded transfers date the history; the profile snapshot (players.current_club_id)
-- is authoritative for where a player is now. Where the two disagree nothing is
-- silently overwritten: the spell is flagged, or inferred from the profile and marked so.
CREATE TABLE IF NOT EXISTS player_club_spells (
    player_id      INTEGER   NOT NULL,
    club_id        INTEGER   NOT NULL,
    during         daterange NOT NULL CHECK (NOT isempty(during)),
    via_kind       transfer_kind NOT NULL,
    transfer_id    BIGINT,                       -- FK -> transfers (move that started the spell)
    source         TEXT NOT NULL DEFAULT 'transfer'
                   CHECK (source IN ('transfer', 'profile')),   -- 'profile' = inferred, no recorded move
    end_uncertain  BOOLEAN NOT NULL DEFAULT FALSE,  -- open-ended here, but the profile shows him elsewhere
    PRIMARY KEY (player_id, during),
    CHECK ((source = 'transfer') = (transfer_id IS NOT NULL))
    -- EXCLUDE constraint ex_no_overlapping_spells is added after the bulk load (03_foreign_keys.sql)
);

-- ternary relationship players x clubs x competitions, per season
CREATE TABLE IF NOT EXISTS player_season_stats (
    player_id       INTEGER     NOT NULL,
    season_start    season_year NOT NULL,
    competition_id  VARCHAR(12) NOT NULL,
    club_id         INTEGER     NOT NULL,
    squad_apps      SMALLINT NOT NULL DEFAULT 0 CHECK (squad_apps >= 0),
    apps            SMALLINT NOT NULL DEFAULT 0 CHECK (apps >= 0),
    goals           SMALLINT NOT NULL DEFAULT 0 CHECK (goals >= 0),
    assists         SMALLINT NOT NULL DEFAULT 0 CHECK (assists >= 0),
    own_goals       SMALLINT NOT NULL DEFAULT 0 CHECK (own_goals >= 0),
    subbed_on       SMALLINT NOT NULL DEFAULT 0 CHECK (subbed_on >= 0),
    subbed_off      SMALLINT NOT NULL DEFAULT 0 CHECK (subbed_off >= 0),
    yellow_cards    SMALLINT NOT NULL DEFAULT 0 CHECK (yellow_cards >= 0),
    second_yellows  SMALLINT NOT NULL DEFAULT 0 CHECK (second_yellows >= 0),
    red_cards       SMALLINT NOT NULL DEFAULT 0 CHECK (red_cards >= 0),
    penalty_goals   SMALLINT NOT NULL DEFAULT 0 CHECK (penalty_goals >= 0),
    minutes         INTEGER CHECK (minutes >= 0),          -- NULL = not recorded
    goals_conceded  SMALLINT NOT NULL DEFAULT 0 CHECK (goals_conceded >= 0),
    clean_sheets    SMALLINT NOT NULL DEFAULT 0 CHECK (clean_sheets >= 0),
    PRIMARY KEY (player_id, season_start, competition_id, club_id),
    CHECK (apps <= squad_apps),
    CHECK (penalty_goals <= goals)
);

CREATE TABLE IF NOT EXISTS injuries (
    injury_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    player_id     INTEGER NOT NULL,
    season_start  season_year,
    injury        TEXT NOT NULL,
    from_date     DATE NOT NULL,
    end_date      DATE,                           -- NULL = ongoing / unknown
    days_missed   INTEGER  CHECK (days_missed >= 0),
    games_missed  SMALLINT CHECK (games_missed >= 0),
    CHECK (end_date IS NULL OR end_date >= from_date)
);

CREATE TABLE IF NOT EXISTS national_teams (
    national_team_id     INTEGER PRIMARY KEY,
    country_id           SMALLINT NOT NULL,       -- FK -> countries (inferred during ETL)
    label                TEXT NOT NULL,
    is_senior            BOOLEAN NOT NULL DEFAULT FALSE,
    inferred_confidence  NUMERIC(4,3) CHECK (inferred_confidence BETWEEN 0 AND 1)
);
-- a country has at most one senior national team
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_senior_team_per_country
    ON national_teams (country_id) WHERE is_senior;

CREATE TABLE IF NOT EXISTS national_team_careers (
    player_id         INTEGER NOT NULL,
    national_team_id  INTEGER NOT NULL,
    caps              SMALLINT NOT NULL DEFAULT 0 CHECK (caps >= 0),
    goals             SMALLINT NOT NULL DEFAULT 0 CHECK (goals >= 0),
    shirt_number      SMALLINT CHECK (shirt_number BETWEEN 1 AND 99),
    career_state      national_state,
    PRIMARY KEY (player_id, national_team_id)
);

-- many-to-many self relationship players <-> players
CREATE TABLE IF NOT EXISTS teammate_links (
    player_id                 INTEGER NOT NULL,
    teammate_id               INTEGER NOT NULL,
    ppg                       NUMERIC(3,2) CHECK (ppg BETWEEN 0 AND 3),   -- points per game together
    joint_goal_participation  SMALLINT,
    minutes_together          INTEGER CHECK (minutes_together >= 0),
    PRIMARY KEY (player_id, teammate_id),
    CHECK (player_id <> teammate_id)
);

CREATE TABLE IF NOT EXISTS club_seasons (
    club_id         INTEGER     NOT NULL,
    season_start    season_year NOT NULL,
    competition_id  VARCHAR(12) NOT NULL,
    rank            SMALLINT CHECK (rank >= 1),
    matches         SMALLINT NOT NULL CHECK (matches >= 0),
    wins            SMALLINT NOT NULL CHECK (wins >= 0),
    draws           SMALLINT NOT NULL CHECK (draws >= 0),
    losses          SMALLINT NOT NULL CHECK (losses >= 0),
    goals_for       SMALLINT NOT NULL CHECK (goals_for >= 0),
    goals_against   SMALLINT NOT NULL CHECK (goals_against >= 0),
    points          SMALLINT,
    manager_name    TEXT,
    PRIMARY KEY (club_id, season_start, competition_id),
    CHECK (wins + draws + losses = matches)       -- results must add up
);

-- ----------------------------------------------------- StatsBomb data linking
-- 1:1 mapping between StatsBomb event-data players and Transfermarkt players
CREATE TABLE IF NOT EXISTS sb_player_links (
    sb_player_id  INTEGER PRIMARY KEY,
    player_id     INTEGER UNIQUE,                 -- FK -> players (NULL = not matched)
    sb_name       TEXT NOT NULL,
    sb_nickname   TEXT,
    sb_country    TEXT,
    method        TEXT NOT NULL CHECK (method IN ('auto', 'manual', 'unmatched')),
    confidence    NUMERIC(4,3) CHECK (confidence BETWEEN 0 AND 1),
    linked_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK ((method = 'unmatched') = (player_id IS NULL))
);

-- StatsBomb teams are either clubs or national teams: exclusive-arc constraint
CREATE TABLE IF NOT EXISTS sb_team_links (
    sb_team_id        INTEGER PRIMARY KEY,
    sb_team_name      TEXT NOT NULL,
    club_id           INTEGER,                    -- FK -> clubs
    national_team_id  INTEGER,                    -- FK -> national_teams
    CHECK (num_nonnulls(club_id, national_team_id) <= 1)
);

-- ------------------------------------------------------ application (OLTP) data
CREATE TABLE IF NOT EXISTS app_users (
    user_id            INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username           CITEXT NOT NULL UNIQUE CHECK (username ~ '^[A-Za-z0-9_.]{3,30}$'),
    display_name       TEXT NOT NULL CHECK (length(display_name) BETWEEN 1 AND 60),
    password_hash      TEXT NOT NULL CHECK (password_hash LIKE '$2%'),   -- bcrypt only
    role               user_role NOT NULL DEFAULT 'scout',
    favourite_club_id  INTEGER,                   -- FK -> clubs
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at      TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS formations (
    formation_id  SMALLINT PRIMARY KEY,
    code          TEXT NOT NULL UNIQUE,            -- '4-3-3'
    name          TEXT NOT NULL,
    description   TEXT
);

CREATE TABLE IF NOT EXISTS slot_roles (
    role_code       TEXT PRIMARY KEY,              -- 'CB', 'ST', 'SUB', ...
    label           TEXT NOT NULL,
    position_group  position_group                 -- NULL for bench
);

-- many-to-many: which detailed positions can fill which role, and how well
CREATE TABLE IF NOT EXISTS position_fit (
    role_code  TEXT NOT NULL,                      -- FK -> slot_roles
    position   TEXT NOT NULL,
    fit        SMALLINT NOT NULL CHECK (fit BETWEEN 1 AND 100),
    PRIMARY KEY (role_code, position)
);

-- weak entity: a slot only exists within its formation
CREATE TABLE IF NOT EXISTS formation_slots (
    formation_id  SMALLINT NOT NULL,               -- FK -> formations
    slot_code     TEXT     NOT NULL,
    role_code     TEXT     NOT NULL,               -- FK -> slot_roles
    x             NUMERIC(5,2) NOT NULL CHECK (x BETWEEN 0 AND 100),
    y             NUMERIC(5,2) NOT NULL CHECK (y BETWEEN 0 AND 100),
    sort_order    SMALLINT NOT NULL,
    is_starter    BOOLEAN NOT NULL DEFAULT TRUE,
    PRIMARY KEY (formation_id, slot_code)
);

-- adjacency between slots, used by the chemistry model
CREATE TABLE IF NOT EXISTS formation_links (
    formation_id  SMALLINT NOT NULL,
    slot_a        TEXT NOT NULL,
    slot_b        TEXT NOT NULL,
    PRIMARY KEY (formation_id, slot_a, slot_b),
    CHECK (slot_a < slot_b)                        -- store each undirected edge once
);

CREATE TABLE IF NOT EXISTS squads (
    squad_id      INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id      INTEGER NOT NULL,                -- FK -> app_users
    name          TEXT NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 60),
    formation_id  SMALLINT NOT NULL,               -- FK -> formations
    budget_eur    eur NOT NULL CHECK (budget_eur BETWEEN 1000000 AND 3000000000),
    max_per_club  SMALLINT NOT NULL DEFAULT 3 CHECK (max_per_club BETWEEN 1 AND 11),
    is_public     BOOLEAN NOT NULL DEFAULT FALSE,
    notes         TEXT CHECK (length(notes) <= 1000),
    version       INTEGER NOT NULL DEFAULT 1,      -- optimistic concurrency control
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (owner_id, name),
    UNIQUE (squad_id, formation_id)                -- target of the composite FK below
);

-- formation_id is functionally dependent on squad_id alone (a partial dependency on the
-- key (squad_id, slot_code), so this table is deliberately not in 2NF): the redundant copy
-- is what lets the composite foreign key fk_sp_slot prove that the slot belongs to the
-- squad's own formation, and fk_sp_squad (squad_id, formation_id) keeps the copy equal to
-- squads.formation_id (ON UPDATE CASCADE), so the redundancy cannot drift.
CREATE TABLE IF NOT EXISTS squad_players (
    squad_id      INTEGER  NOT NULL,
    formation_id  SMALLINT NOT NULL,
    slot_code     TEXT     NOT NULL,
    player_id     INTEGER  NOT NULL,               -- FK -> players
    -- acquisition cost: the player's market value when he was signed, set by
    -- t_squad_player_rules and never re-priced; the budget rule counts this
    cost_eur      eur      NOT NULL,
    is_captain    BOOLEAN  NOT NULL DEFAULT FALSE,
    added_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (squad_id, slot_code),
    UNIQUE (squad_id, player_id)                   -- a player appears once per squad
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_captain_per_squad
    ON squad_players (squad_id) WHERE is_captain;

-- many-to-many: users <-> players they are tracking
CREATE TABLE IF NOT EXISTS watchlist (
    user_id    INTEGER NOT NULL,
    player_id  INTEGER NOT NULL,
    priority   SMALLINT NOT NULL DEFAULT 3 CHECK (priority BETWEEN 1 AND 5),
    note       TEXT CHECK (length(note) <= 500),
    added_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, player_id)
);

-- Transactional outbox for PostgreSQL -> MongoDB synchronisation. Rows are written in the
-- SAME transaction as the change they describe (by triggers, and by the API for activity
-- entries), so a row exists if and only if the change committed. app/sync.py delivers them
-- to MongoDB afterwards; delivery is idempotent, so a crash before processed_at is set
-- only causes a harmless retry.
CREATE TABLE IF NOT EXISTS sync_outbox (
    outbox_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    topic         TEXT NOT NULL CHECK (topic IN ('player', 'activity')),
    entity_id     INTEGER,                        -- players.player_id, for topic 'player'
    payload       JSONB,                          -- the activity entry, for topic 'activity'
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    attempts      SMALLINT NOT NULL DEFAULT 0,
    last_error    TEXT,
    processed_at  TIMESTAMPTZ,
    CHECK ((topic = 'player') = (entity_id IS NOT NULL)),
    CHECK ((topic = 'activity') = (payload IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS ix_outbox_pending ON sync_outbox (outbox_id) WHERE processed_at IS NULL;

-- A retried POST that carries the same Idempotency-Key gets the first response back
-- instead of creating a second squad or player.
CREATE TABLE IF NOT EXISTS idempotency_keys (
    user_id       INTEGER NOT NULL,               -- FK -> app_users
    key           TEXT NOT NULL CHECK (length(key) BETWEEN 8 AND 100),
    endpoint      TEXT NOT NULL,
    request_hash  TEXT NOT NULL,
    response      JSONB,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, key)
);

-- tamper-evident audit trail (written only by a SECURITY DEFINER trigger)
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id     BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    table_name   TEXT NOT NULL,
    operation    TEXT NOT NULL CHECK (operation IN ('INSERT', 'UPDATE', 'DELETE')),
    row_key      JSONB,
    old_data     JSONB,
    new_data     JSONB,
    app_user_id  INTEGER,
    db_user      TEXT NOT NULL DEFAULT current_user,
    changed_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Snapshot date of the Transfermarkt data (ages/contract windows are computed at this date).
-- Stored as a database-level setting (ALTER DATABASE ... SET scoutbase.data_as_of) rather
-- than read from a table: a function without a sub-query can be *inlined* by the planner,
-- which made age calculations over 65k players ~6x faster.
CREATE OR REPLACE FUNCTION data_as_of() RETURNS date
LANGUAGE sql STABLE
AS $$ SELECT coalesce(nullif(current_setting('scoutbase.data_as_of', true), '')::date, current_date) $$;

CREATE OR REPLACE FUNCTION age_at(p_dob date, p_at date DEFAULT NULL) RETURNS integer
LANGUAGE sql STABLE
AS $$ SELECT date_part('year', age(coalesce(p_at, data_as_of()), p_dob))::integer $$;
