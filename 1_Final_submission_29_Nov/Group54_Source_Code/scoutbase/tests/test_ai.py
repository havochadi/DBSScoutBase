"""The AI fair-value model: it must not see a player's own price (no target leakage), beat
its baselines, give calibrated intervals, cover every valued player, explain itself, and
re-score a player an admin changes."""
from __future__ import annotations

from ml import model as M
from tests.conftest import HAALAND, NEWCASTLE, data


def test_no_feature_is_derived_from_the_players_own_price():
    banned = {"market_value_eur", "peak_value_eur", "rating", "value_score", "eur_per_month", "fee_eur"}
    assert not banned & set(M.FEATURES)


def test_club_and_league_levels_are_leave_one_out(pg_admin):
    """Multiplying a player's own value by ten must not move his club/league features."""
    sql = "SELECT club_level, league_level FROM v_player_features WHERE player_id = %s"
    before = pg_admin.execute(sql, (HAALAND,)).fetchone()
    pg_admin.execute("UPDATE players SET peak_value_eur = market_value_eur * 10, market_value_eur = market_value_eur * 10 "
                     "WHERE player_id = %s", (HAALAND,))
    after = pg_admin.execute(sql, (HAALAND,)).fetchone()
    assert before == after                                       # pg_admin rolls back afterwards


def test_model_card_shows_it_beats_both_baselines(client):
    card = data(client.get("/api/ai/model"))["card"]
    m, b = card["metrics"], card["baselines"]
    assert m["r2_log"] > 0.8
    assert m["median_ape"] < b["ridge_regression"]["median_ape"] < b["position_age_median"]["median_ape"]
    assert card["training"]["folds"] == 5 and card["training"]["rows"] > 30_000
    assert abs(m["interval_coverage_80"] - 0.80) < 0.02          # conformal calibration hits its target
    assert card["feature_importance"] and card["calibration"]


def test_one_active_model_per_name(mdb):
    assert mdb.ml_models.count_documents({"name": "fair-value", "active": True}) == 1


def test_every_valued_player_is_scored_consistently(pg_admin):
    missing, bad, version = pg_admin.execute("""
        SELECT (SELECT count(*) FROM v_player_features f WHERE NOT EXISTS
                    (SELECT 1 FROM ai_valuations a WHERE a.player_id = f.player_id)),
               (SELECT count(*) FROM ai_valuations WHERE NOT (low_eur <= predicted_eur AND predicted_eur <= high_eur)),
               (SELECT count(DISTINCT model_version) FROM ai_valuations)""").fetchone()
    assert missing == 0 and bad == 0 and version >= 1


def test_verdicts_follow_the_interval(client):
    for kind in ("undervalued", "overvalued"):
        rows = data(client.get(f"/api/ai/mispriced?kind={kind}&limit=20"))
        assert rows
        for r in rows:
            assert (r["market_value_eur"] < r["low_eur"]) if kind == "undervalued" else (r["market_value_eur"] > r["high_eur"])


def test_explanation_compares_with_league_peers(client):
    d = data(client.get(f"/api/ai/players/{HAALAND}"))
    why = d["explanation"]
    assert d["model_loaded"] and why["peers"]["league_id"] == "GB1"
    groups = {g["group"] for g in why["drivers"]}
    assert {"Age", "Playing time", "Goals & assists", "Contract"} <= groups
    assert "Position & foot" not in groups                      # position is the frame of reference


def test_admin_change_is_rescored_by_the_sync_worker(client, admin, make_player, pg_admin, synced):
    pid = make_player(club=NEWCASTLE, value=2_000_000)
    synced()
    row = pg_admin.execute("SELECT predicted_eur, out_of_fold FROM ai_valuations WHERE player_id = %s", (pid,)).fetchone()
    assert row and row[0] > 0 and row[1] is False                # scored by the saved model, not out-of-fold


def test_player_profile_carries_the_valuation(client):
    p = data(client.get(f"/api/players/{HAALAND}"))
    assert p["ai_value_eur"] and p["value_verdict"] in ("undervalued", "fair", "overvalued")
