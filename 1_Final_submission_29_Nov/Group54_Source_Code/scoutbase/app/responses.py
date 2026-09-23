"""Uniform response envelope: {"data": ..., "trace": [...queries executed...]}."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any

from bson import ObjectId
from fastapi.encoders import jsonable_encoder

from app import trace

ENCODERS = {ObjectId: str, Decimal: float, datetime: lambda d: d.isoformat(), date: lambda d: d.isoformat()}


def ok(data: Any, **extra) -> dict:
    body = {"data": data, "trace": trace.get()}
    body.update(extra)
    return jsonable_encoder(body, custom_encoder=ENCODERS)


def oid(value: str) -> ObjectId:
    from fastapi import HTTPException
    try:
        return ObjectId(value)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(400, "Invalid id") from exc
