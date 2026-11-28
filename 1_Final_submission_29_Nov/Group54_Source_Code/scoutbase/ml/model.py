"""The AI fair-value model: feature preparation, the saved artifact, scoring and explanations.

A gradient-boosted tree ensemble (scikit-learn HistGradientBoostingRegressor) predicts
log(market value) from v_player_features (sql/08_ai.sql). Three models share the features:
the median (the "fair value") and the 10th / 90th percentiles (quantile loss), which give an
80% interval. A market price outside that interval is what the app calls under/overvalued.

The artifact (ml/artifacts/value_model.joblib) is produced by `python -m ml.train` and holds
the three fitted models, the category vocabularies and per-position reference values used by
explain(). It is a local file written by the setup, never loaded from a database or a user
upload (joblib files are pickles: loading one runs code).
"""
from __future__ import annotations

import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

ARTIFACT = Path(__file__).resolve().parent / "artifacts" / "value_model.joblib"

NUMERIC = [
    "age", "height_cm", "league_tier", "big5_league", "club_level", "league_level", "contract_months",
    "years_at_club", "on_loan", "apps_1", "starts_1", "minutes_1", "goals_1", "assists_1", "clean_sheets_1",
    "apps_2", "ga_2", "apps_0", "ga_0", "continental_apps", "played_tier_1", "senior_caps", "senior_goals",
    "youth_caps", "injuries_3y", "days_missed_3y", "currently_injured",
    # derived in prepare()
    "ga_per_app_1", "start_share_1",
]
CATEGORICAL = ["position", "foot"]
FEATURES = CATEGORICAL + NUMERIC

# Groups of related features: how explanations and importances are presented to a manager.
GROUPS = {
    "Age": ["age"],
    "Position & foot": ["position", "foot"],
    "Height": ["height_cm"],
    "Club & league level": ["club_level", "league_level", "league_tier", "big5_league", "played_tier_1"],
    "Playing time": ["apps_1", "starts_1", "minutes_1", "start_share_1", "apps_2", "apps_0"],
    "Goals & assists": ["goals_1", "assists_1", "ga_per_app_1", "ga_2", "ga_0", "clean_sheets_1"],
    "International": ["senior_caps", "senior_goals", "youth_caps"],
    "European football": ["continental_apps"],
    "Contract": ["contract_months", "years_at_club", "on_loan"],
    "Fitness": ["injuries_3y", "days_missed_3y", "currently_injured"],
}

MIN_PEERS = 15            # players needed for a (position, league) peer group in explanations
FEATURES_SQL = "SELECT * FROM v_player_features"
FEATURES_BY_ID_SQL = "SELECT * FROM v_player_features WHERE player_id = ANY(%s)"


def prepare(df: pd.DataFrame, vocab: dict[str, list[str]] | None = None) -> tuple[pd.DataFrame, dict]:
    """Rows of v_player_features -> the model's feature matrix. Categories are mapped to
    integer codes from `vocab` (built from the training data when None); unseen -> NaN."""
    x = pd.DataFrame(index=df.index)
    for col in NUMERIC:
        if col in df.columns:
            x[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    apps = x["apps_1"]
    x["ga_per_app_1"] = np.where(apps >= 5, (x["goals_1"] + x["assists_1"]) / apps.where(apps > 0), np.nan)
    x["start_share_1"] = np.where(apps > 0, x["starts_1"] / apps.where(apps > 0), np.nan)
    if vocab is None:
        vocab = {c: sorted(df[c].dropna().astype(str).unique().tolist()) for c in CATEGORICAL}
    for c in CATEGORICAL:
        codes = {v: i for i, v in enumerate(vocab[c])}
        x[c] = df[c].astype(str).map(codes).astype("float64")
    return x[FEATURES], vocab


def categorical_mask() -> list[bool]:
    return [f in CATEGORICAL for f in FEATURES]


# ------------------------------------------------------------------ the saved artifact
@lru_cache(maxsize=1)
def _load(mtime: float):
    import joblib
    return joblib.load(ARTIFACT)


def load() -> dict | None:
    """The trained artifact, or None before `python -m ml.train` has run. Reloaded when the
    file changes (a retrain while the app is running takes effect without a restart)."""
    if not ARTIFACT.exists():
        return None
    return _load(ARTIFACT.stat().st_mtime)


def predict(art: dict, x: pd.DataFrame) -> pd.DataFrame:
    """Median and calibrated 80% interval in euros. The interval is forced to contain the
    median (independently fitted quantile models can cross), then widened by the conformal
    margin measured on held-out players."""
    mid = art["models"]["q50"].predict(x)
    margin = art.get("conformal_margin", 0.0)       # calibration from training (see ml/train.py)
    lo = np.minimum(art["models"]["q10"].predict(x), mid) - margin
    hi = np.maximum(art["models"]["q90"].predict(x), mid) + margin
    return pd.DataFrame({"predicted": np.exp(mid), "low": np.exp(lo), "high": np.exp(hi)}, index=x.index)


def explain(art: dict, row: pd.Series) -> dict:
    """Why the model values this player as it does, compared with his peers. For each feature
    group, the player's values are replaced with those of the median player of the same position
    in the same league (or of the position worldwide when the league has too few) and the change
    in the prediction is measured. Approximate - groups interact, so the effects do not add up
    exactly - but it answers "what makes him worth more or less than a typical player like him?"."""
    x, _ = prepare(row.to_frame().T, art["vocab"])
    pos, league = str(row.get("position")), row.get("league_id")
    key = f"{pos}|{league}"
    if key in art["reference"]:
        ref, peers = art["reference"][key], {"position": pos, "league_id": league}
    elif pos in art["reference"]:
        ref, peers = art["reference"][pos], {"position": pos, "league_id": None}
    else:
        ref, peers = art["reference"]["__all__"], {"position": None, "league_id": None}
    base = art["models"]["q50"].predict(x)[0]
    out = []
    for group, cols in GROUPS.items():
        if all(c in CATEGORICAL for c in cols):
            continue                                  # position is the frame of reference, not a driver
        alt = x.copy()
        for c in cols:
            if c in CATEGORICAL:
                continue                              # the position itself is the reference frame
            alt[c] = ref.get(c, np.nan)
        delta = base - art["models"]["q50"].predict(alt)[0]
        out.append({"group": group, "effect_pct": round((math.exp(delta) - 1) * 100, 1),
                    "features": {c: _plain(x.iloc[0][c]) for c in cols if c not in CATEGORICAL},
                    "typical": {c: _plain(ref.get(c)) for c in cols if c not in CATEGORICAL}})
    out.sort(key=lambda g: -abs(g["effect_pct"]))
    peer_value = math.exp(art["models"]["q50"].predict(_with(x, ref))[0])
    return {"peers": peers, "peer_value_eur": round(peer_value, -3), "drivers": out}


def _with(x: pd.DataFrame, ref: dict) -> pd.DataFrame:
    """The player's row with every numeric feature set to the reference (a typical peer)."""
    alt = x.copy()
    for c in NUMERIC:
        alt[c] = ref.get(c, np.nan)
    return alt


def _plain(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    return round(float(v), 2)


# ------------------------------------------------------------------ writing predictions
# INSERT ... SELECT from players: a player deleted meanwhile simply gets no row (no FK race)
UPSERT_SQL = """
    INSERT INTO ai_valuations (player_id, model_version, predicted_eur, low_eur, high_eur, out_of_fold, scored_at)
    SELECT p.player_id, %s, %s, %s, %s, %s, now() FROM players p WHERE p.player_id = %s
    ON CONFLICT (player_id) DO UPDATE SET model_version = EXCLUDED.model_version,
        predicted_eur = EXCLUDED.predicted_eur, low_eur = EXCLUDED.low_eur, high_eur = EXCLUDED.high_eur,
        out_of_fold = EXCLUDED.out_of_fold, scored_at = EXCLUDED.scored_at"""


def rescore(conn, ids: list[int]) -> int:
    """Re-score these players with the saved model (the sync worker calls this after an admin
    changes a player). Players who no longer qualify (no market value, deceased) lose their
    valuation. Returns the number scored; 0 when no model has been trained yet."""
    art = load()
    if art is None or not ids:
        return 0
    cur = conn.execute(FEATURES_BY_ID_SQL, (ids,))
    cols = [d.name for d in cur.description]
    rows = cur.fetchall()
    df = pd.DataFrame([r if isinstance(r, (list, tuple)) else [r[c] for c in cols] for r in rows], columns=cols)
    scored = set()
    if len(df):
        x, _ = prepare(df, art["vocab"])
        pred = predict(art, x)
        for pid, (_, p) in zip(df["player_id"], pred.iterrows()):
            conn.execute(UPSERT_SQL, (art["version"], round(p.predicted), round(p.low), round(p.high), False,
                                      int(pid)))
            scored.add(int(pid))
    gone = [i for i in ids if i not in scored]
    if gone:
        conn.execute("DELETE FROM ai_valuations WHERE player_id = ANY(%s)", (gone,))
    return len(scored)
