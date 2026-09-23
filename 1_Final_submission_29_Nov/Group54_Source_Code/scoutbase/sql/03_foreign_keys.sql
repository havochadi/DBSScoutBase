-- =============================================================================
-- Scoutbase | 03 - foreign keys (added after bulk load; validated in one pass)
-- ON DELETE rules encode the business semantics of each relationship:
--   CASCADE  : dependent/weak rows that make no sense without their parent
--   RESTRICT : history that must never silently disappear (transfers, stats)
--   SET NULL : optional descriptive links
-- =============================================================================

ALTER TABLE competitions
    ADD CONSTRAINT fk_comp_country FOREIGN KEY (country_id) REFERENCES countries ON DELETE SET NULL;

ALTER TABLE clubs
    ADD CONSTRAINT fk_club_country FOREIGN KEY (country_id) REFERENCES countries ON DELETE SET NULL,
    ADD CONSTRAINT fk_club_league  FOREIGN KEY (league_id)  REFERENCES competitions ON DELETE SET NULL;

ALTER TABLE club_affiliations
    ADD CONSTRAINT fk_aff_parent FOREIGN KEY (parent_club_id) REFERENCES clubs ON DELETE CASCADE,
    ADD CONSTRAINT fk_aff_child  FOREIGN KEY (child_club_id)  REFERENCES clubs ON DELETE CASCADE;

ALTER TABLE players
    ADD CONSTRAINT fk_player_birth_country FOREIGN KEY (birth_country_id)     REFERENCES countries ON DELETE SET NULL,
    ADD CONSTRAINT fk_player_club          FOREIGN KEY (current_club_id)      REFERENCES clubs ON DELETE SET NULL,
    ADD CONSTRAINT fk_player_loan_club     FOREIGN KEY (on_loan_from_club_id) REFERENCES clubs ON DELETE SET NULL,
    ADD CONSTRAINT fk_player_agent         FOREIGN KEY (agent_id)             REFERENCES agents ON DELETE SET NULL;

ALTER TABLE player_citizenships
    ADD CONSTRAINT fk_cit_player  FOREIGN KEY (player_id)  REFERENCES players ON DELETE CASCADE,
    ADD CONSTRAINT fk_cit_country FOREIGN KEY (country_id) REFERENCES countries ON DELETE RESTRICT;

ALTER TABLE market_valuations
    ADD CONSTRAINT fk_val_player FOREIGN KEY (player_id) REFERENCES players ON DELETE CASCADE;

ALTER TABLE transfers
    ADD CONSTRAINT fk_tr_player    FOREIGN KEY (player_id)    REFERENCES players ON DELETE CASCADE,
    ADD CONSTRAINT fk_tr_from_club FOREIGN KEY (from_club_id) REFERENCES clubs ON DELETE RESTRICT,
    ADD CONSTRAINT fk_tr_to_club   FOREIGN KEY (to_club_id)   REFERENCES clubs ON DELETE RESTRICT;

-- non-standard integrity constraint: a player can never be at two clubs at the same time
ALTER TABLE player_club_spells
    ADD CONSTRAINT ex_no_overlapping_spells EXCLUDE USING gist (player_id WITH =, during WITH &&),
    ADD CONSTRAINT fk_spell_player   FOREIGN KEY (player_id)   REFERENCES players ON DELETE CASCADE,
    ADD CONSTRAINT fk_spell_club     FOREIGN KEY (club_id)     REFERENCES clubs ON DELETE RESTRICT,
    ADD CONSTRAINT fk_spell_transfer FOREIGN KEY (transfer_id) REFERENCES transfers ON DELETE CASCADE;

ALTER TABLE player_season_stats
    ADD CONSTRAINT fk_pss_player FOREIGN KEY (player_id)      REFERENCES players ON DELETE CASCADE,
    ADD CONSTRAINT fk_pss_comp   FOREIGN KEY (competition_id) REFERENCES competitions ON DELETE RESTRICT,
    ADD CONSTRAINT fk_pss_club   FOREIGN KEY (club_id)        REFERENCES clubs ON DELETE RESTRICT;

ALTER TABLE injuries
    ADD CONSTRAINT fk_inj_player FOREIGN KEY (player_id) REFERENCES players ON DELETE CASCADE;

ALTER TABLE national_teams
    ADD CONSTRAINT fk_nt_country FOREIGN KEY (country_id) REFERENCES countries ON DELETE RESTRICT;

ALTER TABLE national_team_careers
    ADD CONSTRAINT fk_ntc_player FOREIGN KEY (player_id)        REFERENCES players ON DELETE CASCADE,
    ADD CONSTRAINT fk_ntc_team   FOREIGN KEY (national_team_id) REFERENCES national_teams ON DELETE CASCADE;

ALTER TABLE teammate_links
    ADD CONSTRAINT fk_tl_player   FOREIGN KEY (player_id)   REFERENCES players ON DELETE CASCADE,
    ADD CONSTRAINT fk_tl_teammate FOREIGN KEY (teammate_id) REFERENCES players ON DELETE CASCADE;

ALTER TABLE club_seasons
    ADD CONSTRAINT fk_cs_club FOREIGN KEY (club_id)        REFERENCES clubs ON DELETE CASCADE,
    ADD CONSTRAINT fk_cs_comp FOREIGN KEY (competition_id) REFERENCES competitions ON DELETE RESTRICT;

ALTER TABLE sb_player_links
    ADD CONSTRAINT fk_sbp_player FOREIGN KEY (player_id) REFERENCES players ON DELETE CASCADE;

ALTER TABLE sb_team_links
    ADD CONSTRAINT fk_sbt_club FOREIGN KEY (club_id)          REFERENCES clubs ON DELETE SET NULL,
    ADD CONSTRAINT fk_sbt_nt   FOREIGN KEY (national_team_id) REFERENCES national_teams ON DELETE SET NULL;

ALTER TABLE app_users
    ADD CONSTRAINT fk_user_club FOREIGN KEY (favourite_club_id) REFERENCES clubs ON DELETE SET NULL;

ALTER TABLE transfers
    ADD CONSTRAINT fk_tr_recorded_by FOREIGN KEY (recorded_by) REFERENCES app_users ON DELETE SET NULL;

ALTER TABLE position_fit
    ADD CONSTRAINT fk_fit_role FOREIGN KEY (role_code) REFERENCES slot_roles ON DELETE CASCADE;

ALTER TABLE formation_slots
    ADD CONSTRAINT fk_slot_formation FOREIGN KEY (formation_id) REFERENCES formations ON DELETE CASCADE,
    ADD CONSTRAINT fk_slot_role      FOREIGN KEY (role_code)    REFERENCES slot_roles ON DELETE RESTRICT;

ALTER TABLE formation_links
    ADD CONSTRAINT fk_link_a FOREIGN KEY (formation_id, slot_a) REFERENCES formation_slots ON DELETE CASCADE,
    ADD CONSTRAINT fk_link_b FOREIGN KEY (formation_id, slot_b) REFERENCES formation_slots ON DELETE CASCADE;

ALTER TABLE squads
    ADD CONSTRAINT fk_squad_owner     FOREIGN KEY (owner_id)     REFERENCES app_users ON DELETE CASCADE,
    ADD CONSTRAINT fk_squad_formation FOREIGN KEY (formation_id) REFERENCES formations ON DELETE RESTRICT;

-- Composite FKs guarantee a squad player sits in a slot of *that squad's* formation.
-- Both are DEFERRABLE so change_squad_formation() can swap formation + slots
-- inside one transaction and have the constraints checked at COMMIT.
ALTER TABLE squad_players
    ADD CONSTRAINT fk_sp_squad FOREIGN KEY (squad_id, formation_id)
        REFERENCES squads (squad_id, formation_id) ON DELETE CASCADE ON UPDATE CASCADE
        DEFERRABLE INITIALLY IMMEDIATE,
    ADD CONSTRAINT fk_sp_slot FOREIGN KEY (formation_id, slot_code)
        REFERENCES formation_slots (formation_id, slot_code)
        DEFERRABLE INITIALLY IMMEDIATE,
    ADD CONSTRAINT fk_sp_player FOREIGN KEY (player_id) REFERENCES players ON DELETE CASCADE;

ALTER TABLE watchlist
    ADD CONSTRAINT fk_wl_user   FOREIGN KEY (user_id)   REFERENCES app_users ON DELETE CASCADE,
    ADD CONSTRAINT fk_wl_player FOREIGN KEY (player_id) REFERENCES players ON DELETE CASCADE;

ALTER TABLE idempotency_keys
    ADD CONSTRAINT fk_idem_user FOREIGN KEY (user_id) REFERENCES app_users ON DELETE CASCADE;
