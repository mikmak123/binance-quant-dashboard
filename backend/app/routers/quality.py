from __future__ import annotations

import asyncio
import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from .. import analytics as A
from .. import db, ingest
from ..data import read_bars, read_flags
from ..config import settings

router = APIRouter(prefix="/api/quality", tags=["data quality"])
_background: set[asyncio.Task] = set()  # keep references so tasks aren't garbage-collected


def _coverage() -> list[dict]:
    k = db.klines
    with db.engine().connect() as conn:
        rows = conn.execute(
            select(k.c.symbol, k.c.interval, func.count(), func.min(k.c.open_time),
                   func.max(k.c.open_time), func.max(k.c.ingested_at), func.max(k.c.source))
            .group_by(k.c.symbol, k.c.interval).order_by(k.c.symbol, k.c.interval)
        ).all()
    now = int(time.time() * 1000)
    out = []
    for sym, iv, n, first, last, ingested, source in rows:
        step = A.INTERVAL_MS[iv]
        expected = (last - first) // step + 1
        out.append({
            "symbol": sym, "interval": iv, "rows": n, "expected_rows": expected,
            "completeness": round(n / expected, 4) if expected else None,
            "first": first, "last": last,
            # minutes since the newest bar closed (0 while it is still forming)
            "staleness_minutes": round(max(0, now - (last + step)) / 60_000, 1) if last else None,
            "ingested_at": ingested.isoformat() if ingested else None, "source": source,
        })
    return out


@router.get("/coverage")
async def coverage():
    return {"universe": settings.universe, "coverage": await asyncio.to_thread(_coverage)}


def _report(symbol: str, interval: str, z: float) -> dict:
    bars = read_bars(symbol, interval)
    flags = read_flags(symbol, interval)
    rep = A.data_quality(bars, interval, dict(zip(flags["time"].to_list(), flags["flag"].to_list())), z_threshold=z)
    rep["symbol"], rep["interval"] = symbol, interval
    rep["flags"] = [{"open_time": r["time"], "flag": r["flag"], "note": r["note"],
                     "created_at": r["created_at"].isoformat() if r["created_at"] else None}
                    for r in flags.iter_rows(named=True)]
    # thin close series so the UI can plot issues on the price line
    if bars.height:
        rep["series"] = {"time": bars["time"].to_list(), "close": bars["close"].round(8).to_list()}
    return rep


@router.get("/report")
async def report(symbol: str = "BTCUSDT", interval: str = "1d", z: float = Query(6.0, ge=2, le=20)):
    if interval not in A.INTERVAL_MS:
        raise HTTPException(400, "bad interval")
    return await asyncio.to_thread(_report, symbol.upper(), interval, z)


class FlagRequest(BaseModel):
    symbol: str
    interval: str
    open_time: int
    flag: Literal["bad", "good"]
    note: str | None = None


@router.post("/flags")
async def set_flag(req: FlagRequest):
    await asyncio.to_thread(db.upsert_flag, req.symbol.upper(), req.interval, req.open_time, req.flag, req.note)
    return {"ok": True}


@router.delete("/flags")
async def clear_flag(symbol: str, interval: str, open_time: int):
    await asyncio.to_thread(db.delete_flag, symbol.upper(), interval, open_time)
    return {"ok": True}


def _runs(limit: int) -> list[dict]:
    r = db.ingestion_runs
    with db.engine().connect() as conn:
        rows = conn.execute(select(r).order_by(r.c.id.desc()).limit(limit)).mappings().all()
    out = []
    for row in rows:
        d = dict(row)
        for key in ("started_at", "finished_at"):
            d[key] = d[key].isoformat() if d[key] else None
        if row["finished_at"] and row["started_at"]:
            d["duration_s"] = round((row["finished_at"] - row["started_at"]).total_seconds(), 2)
        out.append(d)
    return out


@router.get("/runs")
async def runs(limit: int = Query(50, le=500)):
    return await asyncio.to_thread(_runs, limit)


@router.post("/runs")
async def trigger_run():
    """Kick off an ingestion pass now (returns immediately; poll /runs for the result)."""
    task = asyncio.create_task(ingest.run_once())
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"ok": True, "message": "ingestion started"}
