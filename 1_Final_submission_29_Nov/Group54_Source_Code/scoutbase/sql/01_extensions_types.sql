-- =============================================================================
-- Scoutbase | 01 - extensions, enum types, domains, helper functions
-- Target: PostgreSQL 16+ (tested on 16.13; compatible with 17/18)
-- =============================================================================

CREATE EXTENSION IF NOT EXISTS pg_trgm;      -- trigram similarity for fuzzy name search
CREATE EXTENSION IF NOT EXISTS unaccent;     -- accent-insensitive search ("Mbappe" = "Mbappé")
CREATE EXTENSION IF NOT EXISTS citext;       -- case-insensitive usernames
CREATE EXTENSION IF NOT EXISTS btree_gist;   -- exclusion constraints mixing = and && (club spells)
CREATE EXTENSION IF NOT EXISTS pgcrypto;     -- bcrypt password hashing *inside* the database

-- ---------------------------------------------------------------- enum types
DO $$ BEGIN
    CREATE TYPE position_group   AS ENUM ('Goalkeeper', 'Defender', 'Midfield', 'Attack');
    CREATE TYPE foot_type        AS ENUM ('left', 'right', 'both');
    CREATE TYPE transfer_kind    AS ENUM ('Transfer', 'Loan', 'Return from loan', 'Draft');
    CREATE TYPE competition_kind AS ENUM ('league', 'cup', 'continental', 'other');
    CREATE TYPE national_state   AS ENUM ('current', 'recent', 'former', 'retired');
    CREATE TYPE user_role        AS ENUM ('scout', 'manager', 'admin');
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- ------------------------------------------------------------------- domains
-- Money is stored in whole euros as BIGINT (no floating point rounding errors).
DO $$ BEGIN
    CREATE DOMAIN eur         AS BIGINT   CHECK (VALUE >= 0);
    CREATE DOMAIN season_year AS SMALLINT CHECK (VALUE BETWEEN 1880 AND 2100);
EXCEPTION WHEN duplicate_object THEN NULL;
END $$;

-- ----------------------------------------------------------- helper functions
-- unaccent() is only STABLE, so it cannot be used in a generated column or an
-- index expression. Wrapping it with an explicit dictionary makes it IMMUTABLE.
CREATE OR REPLACE FUNCTION f_unaccent(text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT
AS $$ SELECT public.unaccent('public.unaccent'::regdictionary, $1) $$;

-- Per-request identity, set by the API with set_config(..., is_local => true).
-- Used by row-level security policies and the audit trigger.
CREATE OR REPLACE FUNCTION app_user_id() RETURNS integer
LANGUAGE sql STABLE
AS $$ SELECT nullif(current_setting('app.user_id', true), '')::integer $$;

CREATE OR REPLACE FUNCTION app_role() RETURNS text
LANGUAGE sql STABLE
AS $$ SELECT coalesce(nullif(current_setting('app.role', true), ''), 'anonymous') $$;
