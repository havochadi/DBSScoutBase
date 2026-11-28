-- =============================================================================
-- Scoutbase | 10 - "bench" schema: a relational copy of the StatsBomb event data.
-- The same ~826k events live in MongoDB (primary store) and here, so the
-- SQL-vs-NoSQL benchmark compares both engines on identical data.
-- Design: hybrid relational + JSONB. Columns every event shares are typed
-- columns; the type-specific payload (pass/shot/carry/...) goes to JSONB.
-- =============================================================================
CREATE SCHEMA IF NOT EXISTS bench;

CREATE TABLE IF NOT EXISTS bench.sb_matches (
    match_id      INTEGER PRIMARY KEY,
    competition   TEXT NOT NULL,
    season        TEXT NOT NULL,
    match_date    DATE NOT NULL,
    home_team_id  INTEGER NOT NULL,
    home_team     TEXT NOT NULL,
    away_team_id  INTEGER NOT NULL,
    away_team     TEXT NOT NULL,
    home_score    SMALLINT,
    away_score    SMALLINT
);

CREATE TABLE IF NOT EXISTS bench.sb_events (
    event_id            UUID PRIMARY KEY,
    match_id            INTEGER NOT NULL REFERENCES bench.sb_matches ON DELETE CASCADE,
    idx                 INTEGER NOT NULL,
    period              SMALLINT NOT NULL,
    minute              SMALLINT NOT NULL,
    second              SMALLINT NOT NULL,
    type                TEXT NOT NULL,
    possession          INTEGER,
    possession_team_id  INTEGER,
    play_pattern        TEXT,
    team_id             INTEGER,
    team                TEXT,
    player_id           INTEGER,
    player              TEXT,
    position            TEXT,
    x                   DOUBLE PRECISION CHECK (x BETWEEN 0 AND 120),
    y                   DOUBLE PRECISION CHECK (y BETWEEN 0 AND 80),
    end_x               DOUBLE PRECISION,
    end_y               DOUBLE PRECISION,
    outcome             TEXT,
    xg                  DOUBLE PRECISION CHECK (xg BETWEEN 0 AND 1),
    under_pressure      BOOLEAN NOT NULL DEFAULT FALSE,
    details             JSONB,
    UNIQUE (match_id, idx)
);

-- scratch table for write benchmarks (bulk insert / point update); mirrors a MongoDB
-- collection that only has the default _id index
CREATE TABLE IF NOT EXISTS bench.write_test (
    event_id   UUID PRIMARY KEY,
    match_id   INTEGER NOT NULL,
    idx        INTEGER NOT NULL,
    type       TEXT NOT NULL,
    minute     SMALLINT,
    second     SMALLINT,
    team_id    INTEGER,
    player_id  INTEGER,
    x          DOUBLE PRECISION,
    y          DOUBLE PRECISION,
    outcome    TEXT,
    details    JSONB
);
