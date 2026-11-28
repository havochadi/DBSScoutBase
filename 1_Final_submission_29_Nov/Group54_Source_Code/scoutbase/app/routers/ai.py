"""The AI fair-value model (ml/): its model card, per-player valuations with explanations,
and the market's most mispriced players.

Polyglot on purpose: the model card is a nested, version-specific document in MongoDB
(ml_models); the predictions are rows in PostgreSQL (ai_valuations), because recruitment
queries filter and join them with relational data.
"""
from __future__ import annotations

from typing import Literal

import pandas as pd
from fastapi import APIRouter, HTTPException, Query

from app.db import mongo, pg
from app.responses import ok
from ml import model as M

router = APIRouter(prefix="/api/ai", tags=["ai"])


@router.get("/model")
def model_card():
    card = mongo().one("ml_models", {"name": "fair-value", "active": True},
                       label="active model card (model registry document)")
    if not card:
        raise HTTPException(404, "No model trained yet - run python -m ml.train")
    with pg() as db:
        summary = db.one("""SELECT count(*) AS scored,
                                   count(*) FILTER (WHERE verdict = 'undervalued') AS undervalued,
                                   count(*) FILTER (WHERE verdict = 'overvalued')  AS overvalued,
                                   count(*) FILTER (WHERE verdict = 'fair')        AS fair,
                                   max(scored_at) AS last_scored,
                                   count(*) FILTER (WHERE model_version <> %s)     AS other_version
                            FROM v_value_gap""", (card["_id"],), label="predictions in PostgreSQL")
    return ok({"card": card, "predictions": summary})


@router.get("/players/{player_id}")
def valuation(player_id: int):
    """The model's valuation of one player and what drives it."""
    with pg() as db:
        gap = db.one("SELECT * FROM v_value_gap WHERE player_id = %s", (player_id,), label="valuation (v_value_gap)")
        feats = db.all(M.FEATURES_BY_ID_SQL, ([player_id],),
                       label="the player's features (v_player_features: the view the model was trained on)")
    if not gap or not feats:
        raise HTTPException(404, "No AI valuation for this player (only players with a market value are scored)")
    art = M.load()
    why = M.explain(art, pd.Series(feats[0])) if art else None
    if why and why["peers"]["league_id"]:
        with pg() as db:
            why["peers"]["league"] = db.val("SELECT name FROM competitions WHERE competition_id = %s",
                                            (why["peers"]["league_id"],), label="peer league name")
    return ok({"valuation": gap, "explanation": why, "model_loaded": art is not None,
               "features": {k: v for k, v in feats[0].items() if k not in ("market_value_eur", "trainable")}})


@router.get("/mispriced")
def mispriced(kind: Literal["undervalued", "overvalued"] = "undervalued",
              position: Literal["Goalkeeper", "Defender", "Midfield", "Attack"] | None = None,
              max_age: int | None = Query(None, ge=16, le=45), max_value: int | None = Query(None, ge=0),
              min_rating: int = Query(70, ge=40, le=99), max_tier: int | None = Query(None, ge=1, le=5),
              limit: int = Query(25, ge=5, le=100)):
    """The market's most mispriced players by the model: price outside its 80% interval,
    ordered by how far (fair value / price). "Moneyball" targets, or sell-high candidates."""
    order = "g.fair_ratio DESC" if kind == "undervalued" else "g.fair_ratio ASC"
    with pg() as db:
        rows = db.all(f"""
            SELECT c.player_id, c.name, c.age, c.position, c.club_name, c.current_club_id, c.league_name,
                   c.league_tier, c.rating, c.contract_expires, c.image_url, g.market_value_eur, g.predicted_eur,
                   g.low_eur, g.high_eur, g.gap_eur, g.fair_ratio, g.verdict
            FROM v_value_gap g
            JOIN v_player_card c USING (player_id)
            WHERE g.verdict = %(kind)s
              AND c.rating >= %(min_rating)s
              AND (%(position)s::text IS NULL OR c.position_group = %(position)s::position_group)
              AND (%(max_age)s::int IS NULL OR c.age <= %(max_age)s)
              AND (%(max_value)s::bigint IS NULL OR g.market_value_eur <= %(max_value)s)
              AND (%(max_tier)s::int IS NULL OR c.league_tier <= %(max_tier)s)
            ORDER BY {order}, c.rating DESC
            LIMIT %(limit)s""", {"kind": kind, "position": position, "max_age": max_age, "max_value": max_value,
                                  "min_rating": min_rating, "max_tier": max_tier, "limit": limit},
                      label=f"{kind} players: price outside the model's 80% interval (view join)")
    return ok(rows)
