"""Train, evaluate and publish the AI fair-value model.

    python -m ml.train            # about 1-2 minutes

1. Reads v_player_features (PostgreSQL): one row per valued player, features engineered in SQL.
2. 5-fold cross-validation. Every trainable player gets an OUT-OF-FOLD prediction from a
   model that never saw him, and the folds give honest accuracy figures. Two baselines are
   scored on the same folds: the median value of players of the same position and age band,
   and a ridge regression - the gradient-boosted model has to beat both to earn its place.
3. Fits the final models on all trainable players and saves ml/artifacts/value_model.joblib.
4. Writes every prediction to PostgreSQL (ai_valuations, joined by the recruitment queries)
   and the model card - parameters, metrics, baselines, feature importance, calibration - to
   MongoDB (ml_models, a model registry: one nested document per trained version).
"""
from __future__ import annotations

import argparse
import io
import sys
import time
from datetime import datetime, timezone

import joblib
import numpy as np
import pandas as pd
import psycopg
from pymongo import MongoClient
from sklearn import __version__ as sklearn_version
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.impute import SimpleImputer
from sklearn.inspection import permutation_importance
from sklearn.linear_model import Ridge
from sklearn.model_selection import KFold
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from app.config import settings
from ml import model as M
from mongo import schema

PARAMS = dict(max_iter=500, learning_rate=0.05, max_leaf_nodes=31, min_samples_leaf=40,
              l2_regularization=1.0, early_stopping=False, random_state=42)
QUANTILES = {"q10": 0.10, "q50": None, "q90": 0.90}
FOLDS = 5


def gbm(quantile: float | None) -> HistGradientBoostingRegressor:
    loss = dict(loss="quantile", quantile=quantile) if quantile else dict(loss="squared_error")
    return HistGradientBoostingRegressor(categorical_features=M.categorical_mask(), **loss, **PARAMS)


def ridge():
    cat = [M.FEATURES.index(c) for c in M.CATEGORICAL]
    num = [i for i in range(len(M.FEATURES)) if i not in cat]
    pre = ColumnTransformer([
        ("cat", make_pipeline(SimpleImputer(strategy="most_frequent"),
                              OneHotEncoder(handle_unknown="ignore")), cat),
        ("num", make_pipeline(SimpleImputer(strategy="median", add_indicator=True), StandardScaler()), num)])
    return make_pipeline(pre, Ridge(alpha=3.0))


def age_band(age: pd.Series) -> pd.Series:
    return pd.cut(age, [0, 19, 21, 23, 25, 27, 29, 31, 33, 60], labels=False)


def metrics(y_log: np.ndarray, pred_log: np.ndarray) -> dict:
    """Accuracy in the units a manager cares about, plus R^2 on the log scale the model fits."""
    ape = np.abs(np.exp(pred_log) - np.exp(y_log)) / np.exp(y_log)
    ss_res = float(np.sum((y_log - pred_log) ** 2))
    ss_tot = float(np.sum((y_log - y_log.mean()) ** 2))
    return {"r2_log": round(1 - ss_res / ss_tot, 4),
            "mae_log": round(float(np.mean(np.abs(y_log - pred_log))), 4),
            "median_ape": round(float(np.median(ape)), 4),
            "within_25pct": round(float(np.mean(ape <= 0.25)), 4),
            "within_50pct": round(float(np.mean(ape <= 0.50)), 4)}


def load_features(conn) -> pd.DataFrame:
    cur = conn.execute(M.FEATURES_SQL)
    cols = [d.name for d in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=cols)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-publish", action="store_true", help="evaluate only (do not write the databases)")
    args = ap.parse_args(argv)
    s = settings()
    t0 = time.perf_counter()

    with psycopg.connect(s.pg_admin_db_dsn) as conn:
        df = load_features(conn)
        as_of = conn.execute("SELECT data_as_of()").fetchone()[0]
    train = df[df["trainable"]].reset_index(drop=True)
    x_all, vocab = M.prepare(train)
    y = np.log(train["market_value_eur"].astype("float64").to_numpy())
    print(f"[ml] {len(df):,} valued players, {len(train):,} trainable (valued in the last 12 months); "
          f"{len(M.FEATURES)} features")

    # ------------------------------------------------------------ cross-validation
    oof = {k: np.zeros(len(train)) for k in QUANTILES}
    base_group = np.zeros(len(train))
    base_ridge = np.zeros(len(train))
    importances = []
    folds = KFold(FOLDS, shuffle=True, random_state=42)
    for k, (tr, va) in enumerate(folds.split(x_all)):
        t = time.perf_counter()
        for name, q in QUANTILES.items():
            m = gbm(q).fit(x_all.iloc[tr], y[tr])
            oof[name][va] = m.predict(x_all.iloc[va])
            if name == "q50" and k == 0:
                # permutation importance on held-out rows: how much worse the model gets when
                # one feature is shuffled (model-agnostic, measured on data it never saw)
                pi = permutation_importance(m, x_all.iloc[va], y[va], n_repeats=3, random_state=0,
                                            scoring="neg_mean_absolute_error", n_jobs=1)
                importances = pi.importances_mean
        # baseline 1: median log value of the same position group and age band (training fold)
        key = train["position_group"].astype(str) + "|" + age_band(train["age"].astype(float)).astype(str)
        med = pd.Series(y[tr]).groupby(key.iloc[tr].to_numpy()).median()
        base_group[va] = key.iloc[va].map(med).fillna(float(np.median(y[tr]))).to_numpy()
        # baseline 2: ridge regression on the same features
        base_ridge[va] = ridge().fit(x_all.iloc[tr], y[tr]).predict(x_all.iloc[va])
        print(f"   fold {k + 1}/{FOLDS}  {time.perf_counter() - t:5.1f}s")

    lo = np.minimum(oof["q10"], oof["q50"])
    hi = np.maximum(oof["q90"], oof["q50"])
    raw_coverage = float(np.mean((y >= lo) & (y <= hi)))
    # Conformalised quantile regression: quantile models are often over-confident, so widen
    # the interval by the 80th percentile of the held-out "nonconformity" scores
    # max(lo - y, y - hi). Computed on out-of-fold predictions, the calibrated interval covers
    # ~80% of players the model has not seen - so "outside the interval" means what it says.
    scores = np.maximum(lo - y, y - hi)
    margin = float(np.quantile(scores, min(1.0, 0.8 * (1 + 1 / len(y)))))
    lo, hi = lo - margin, hi + margin
    result = metrics(y, oof["q50"])
    result["interval_coverage_80_raw"] = round(raw_coverage, 4)
    result["interval_coverage_80"] = round(float(np.mean((y >= lo) & (y <= hi))), 4)
    result["conformal_margin_log"] = round(margin, 4)
    result["interval_median_width"] = round(float(np.median(np.exp(hi - lo))), 2)
    baselines = {"position_age_median": metrics(y, base_group), "ridge_regression": metrics(y, base_ridge)}
    print(f"[ml] gradient boosting   R2(log) {result['r2_log']:.3f}  median error {result['median_ape']:.1%}  "
          f"within 50% {result['within_50pct']:.1%}\n"
          f"[ml] 80% interval coverage {result['interval_coverage_80_raw']:.1%} raw -> "
          f"{result['interval_coverage_80']:.1%} after conformal calibration (margin x{np.exp(margin):.2f})")
    for name, b in baselines.items():
        print(f"[ml] baseline {name:<20s} R2(log) {b['r2_log']:.3f}  median error {b['median_ape']:.1%}")

    # error by position group and by league level, calibration by predicted decile
    by_group = []
    for g, idx in train.groupby("position_group").groups.items():
        idx = np.asarray(list(idx))
        by_group.append({"group": str(g), "n": int(len(idx)), **metrics(y[idx], oof["q50"][idx])})
    tier = train["league_tier"].fillna(0).astype(int).clip(upper=3).map({0: "no league", 1: "top flight",
                                                                         2: "second tier", 3: "third tier +"})
    by_tier = []
    for g, idx in tier.groupby(tier).groups.items():
        idx = np.asarray(list(idx))
        by_tier.append({"tier": str(g), "n": int(len(idx)), **metrics(y[idx], oof["q50"][idx])})
    dec = pd.qcut(oof["q50"], 10, labels=False)
    calibration = [{"decile": int(d) + 1,
                    "predicted_median_eur": round(float(np.exp(np.median(oof["q50"][dec == d]))), -3),
                    "actual_median_eur": round(float(np.exp(np.median(y[dec == d]))), -3)}
                   for d in range(10)]
    feat_imp = sorted(({"feature": f, "importance": round(float(v), 5)} for f, v in zip(M.FEATURES, importances)),
                      key=lambda r: -r["importance"])
    group_imp = sorted(({"group": g, "importance": round(sum(r["importance"] for r in feat_imp if r["feature"] in cols), 5)}
                        for g, cols in M.GROUPS.items()), key=lambda r: -r["importance"])
    resid = y - oof["q50"]
    hist, edges = np.histogram(np.clip(resid, -2, 2), bins=20, range=(-2, 2))

    # ------------------------------------------------------------ final models
    t = time.perf_counter()
    final = {name: gbm(q).fit(x_all, y) for name, q in QUANTILES.items()}
    version = "fair-value-" + datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    # reference values for explanations: the median player of the same position in the same
    # league (the peers a manager compares him with), falling back to the position worldwide
    reference = {"__all__": x_all.median(numeric_only=True).to_dict()}
    for pos, idx in train.groupby("position").groups.items():
        reference[str(pos)] = x_all.loc[idx].median(numeric_only=True).to_dict()
    for (pos, league), idx in train.groupby(["position", "league_id"]).groups.items():
        if len(idx) >= M.MIN_PEERS:
            reference[f"{pos}|{league}"] = x_all.loc[idx].median(numeric_only=True).to_dict()
    art = {"version": version, "features": M.FEATURES, "vocab": vocab, "models": final,
           "reference": reference, "conformal_margin": margin, "sklearn": sklearn_version, "data_as_of": str(as_of)}
    print(f"[ml] final models fitted in {time.perf_counter() - t:.1f}s")

    # predictions: out-of-fold for trainable players, final model for the rest
    rest = df[~df["trainable"]].reset_index(drop=True)
    preds = pd.DataFrame({"player_id": train["player_id"], "predicted": np.exp(oof["q50"]),
                          "low": np.exp(lo), "high": np.exp(hi), "oof": True})
    if len(rest):
        xr, _ = M.prepare(rest, vocab)
        pr = M.predict(art, xr)
        preds = pd.concat([preds, pd.DataFrame({"player_id": rest["player_id"], "predicted": pr["predicted"],
                                                "low": pr["low"], "high": pr["high"], "oof": False})])
    preds["verdict"] = np.select(
        [df.set_index("player_id").loc[preds["player_id"], "market_value_eur"].to_numpy() < preds["low"].to_numpy(),
         df.set_index("player_id").loc[preds["player_id"], "market_value_eur"].to_numpy() > preds["high"].to_numpy()],
        ["undervalued", "overvalued"], "fair")
    verdicts = preds["verdict"].value_counts().to_dict()
    print(f"[ml] verdicts: {verdicts}")

    if args.no_publish:
        print("[ml] --no-publish: nothing written")
        return 0

    M.ARTIFACT.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(art, M.ARTIFACT, compress=3)
    print(f"[ml] saved {M.ARTIFACT.relative_to(M.ARTIFACT.parents[2])} "
          f"({M.ARTIFACT.stat().st_size / 1e6:.1f} MB)")

    with psycopg.connect(s.pg_admin_db_dsn) as conn:
        conn.execute("TRUNCATE ai_valuations")
        buf = io.StringIO()
        for r in preds.itertuples(index=False):
            buf.write(f"{int(r.player_id)}\t{version}\t{round(r.predicted)}\t{round(r.low)}\t{round(r.high)}\t"
                      f"{'t' if r.oof else 'f'}\n")
        with conn.cursor() as cur, cur.copy("COPY ai_valuations (player_id, model_version, predicted_eur, "
                                            "low_eur, high_eur, out_of_fold) FROM STDIN") as cp:
            cp.write(buf.getvalue())
        conn.execute("INSERT INTO app_settings (key, value) VALUES ('ai_model_version', %s) "
                     "ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()", (version,))
        conn.commit()
    print(f"[ml] {len(preds):,} predictions written to PostgreSQL ai_valuations")

    client = MongoClient(s.mongo_admin_uri, tz_aware=True)
    mdb = client[s.mongo_db]
    if "ml_models" not in mdb.list_collection_names():
        schema.apply_validators(mdb)
        mdb.ml_models.create_indexes(schema.INDEXES["ml_models"])
    card = {
        "_id": version, "name": "fair-value", "active": True, "created_at": datetime.now(timezone.utc),
        "task": "Predict a player's market value from his profile and output (not from his price).",
        "target": "log(market_value_eur)",
        "algorithm": {"type": "HistGradientBoostingRegressor", "library": f"scikit-learn {sklearn_version}",
                      "params": {k: v for k, v in PARAMS.items()}, "quantiles": [0.1, 0.5, 0.9]},
        "training": {"rows": int(len(train)), "scored": int(len(preds)), "data_as_of": str(as_of),
                     "folds": FOLDS, "features": M.FEATURES,
                     "feature_groups": {g: cols for g, cols in M.GROUPS.items()},
                     "seconds": round(time.perf_counter() - t0, 1)},
        "metrics": result, "baselines": baselines, "by_position_group": by_group, "by_league_level": by_tier,
        "feature_importance": feat_imp, "group_importance": group_imp, "calibration": calibration,
        "residuals": {"bin_edges_log": [round(float(e), 2) for e in edges], "counts": [int(c) for c in hist]},
        "verdicts": {k: int(v) for k, v in verdicts.items()},
    }
    mdb.ml_models.update_many({"name": "fair-value", "active": True}, {"$set": {"active": False}})
    mdb.ml_models.insert_one(card)
    client.close()
    print(f"[ml] model card {version} stored in MongoDB ml_models; total {time.perf_counter() - t0:.0f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
