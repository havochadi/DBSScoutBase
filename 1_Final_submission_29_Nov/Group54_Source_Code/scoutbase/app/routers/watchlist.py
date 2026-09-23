"""Personal watchlist (users <-> players, many-to-many). RLS keeps it private."""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.db import Principal, pg
from app.responses import ok
from app.security import current_user

router = APIRouter(prefix="/api/watchlist", tags=["watchlist"])


class WatchIn(BaseModel):
    player_id: int
    priority: int = Field(3, ge=1, le=5)
    note: str | None = Field(None, max_length=500)


@router.get("")
def my_watchlist(user: Principal = Depends(current_user)):
    with pg(user) as db:
        rows = db.all("""
            SELECT w.player_id, w.priority, w.note, w.added_at, c.name, c.age, c.position, c.club_name,
                   c.market_value_eur, c.rating, c.contract_expires, m.eur_per_month,
                   (SELECT v.value_eur FROM market_valuations v WHERE v.player_id = w.player_id
                      AND v.valuation_date <= w.added_at::date ORDER BY v.valuation_date DESC LIMIT 1) AS value_when_added
            FROM watchlist w
            JOIN v_player_card c USING (player_id)
            LEFT JOIN mv_value_momentum m USING (player_id)
            ORDER BY w.priority, c.market_value_eur DESC NULLS LAST""",
                      label="my watchlist (RLS: only rows where user_id = app_user_id())")
    return ok(rows)


@router.post("")
def add(body: WatchIn, user: Principal = Depends(current_user)):
    with pg(user) as db:
        db.exec("""INSERT INTO watchlist (user_id, player_id, priority, note) VALUES (app_user_id(), %s, %s, %s)
                   ON CONFLICT (user_id, player_id) DO UPDATE SET priority = EXCLUDED.priority,
                                                                 note = EXCLUDED.note""",
                (body.player_id, body.priority, body.note), label="upsert watchlist entry")
    return ok({"player_id": body.player_id, "watching": True})


@router.delete("/{player_id}")
def remove(player_id: int, user: Principal = Depends(current_user)):
    with pg(user) as db:
        db.exec("DELETE FROM watchlist WHERE player_id = %s", (player_id,),
                label="delete (RLS restricts to own rows - no user_id filter needed)")
    return ok({"player_id": player_id, "watching": False})
