-- =============================================================================
-- Scoutbase | 10b - indexes for the bench schema (mirror the MongoDB indexes so
-- the comparison is fair: same access paths on both sides)
-- =============================================================================
CREATE INDEX IF NOT EXISTS ix_bev_match_type  ON bench.sb_events (match_id, type);
CREATE INDEX IF NOT EXISTS ix_bev_player_type ON bench.sb_events (player_id, type);
CREATE INDEX IF NOT EXISTS ix_bev_team_type   ON bench.sb_events (team_id, type);
-- spatial range queries on the pitch (MongoDB uses a 2d index for the same query)
CREATE INDEX IF NOT EXISTS ix_bev_type_xy     ON bench.sb_events (type, x, y);
-- true spatial index (R-tree over points) - the counterpart of MongoDB's 2d index
CREATE INDEX IF NOT EXISTS ix_bev_point       ON bench.sb_events USING gist (point(x, y));
-- JSONB containment, e.g. details @> '{"shot": {"outcome": {"name": "Goal"}}}'
CREATE INDEX IF NOT EXISTS ix_bev_details     ON bench.sb_events USING gin (details jsonb_path_ops);
ANALYZE bench.sb_matches;
ANALYZE bench.sb_events;
