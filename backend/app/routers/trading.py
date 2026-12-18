"""Reference data (instruments), paper-trading blotter, and tick data endpoints."""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from .. import analytics as A
from .. import instruments as I
from .. import ticks as TK
from ..blotter import run_blotter
from ..config import settings
from ..data import align_closes, load_bars

router = APIRouter(prefix="/api", tags=["trading"])
_background: set[asyncio.Task] = set()


# ------------------------------------------------------------------ instruments
@router.get("/instruments")
async def instruments(symbol: str | None = None):
    df = await asyncio.to_thread(I.read_instruments, symbol.upper() if symbol else None)
    if symbol and df.is_empty():
        await I.refresh([symbol.upper()])
        df = await asyncio.to_thread(I.read_instruments, symbol.upper())
    rows = df.to_dicts()
    for r in rows:
        r["updated_at"] = r["updated_at"].isoformat() if r.get("updated_at") else None
        r["price_decimals"] = I.decimals(r["tick_size"])
        r["qty_decimals"] = I.decimals(r["step_size"])
    return rows


@router.post("/instruments/refresh")
async def refresh_instruments():
    n = await I.refresh(list(dict.fromkeys(settings.universe + settings.tick_symbols)))
    return {"ok": True, "rows": n}


# ------------------------------------------------------------------ blotter
class BlotterRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: list(settings.universe))
    lookback_days: int = Field(730, ge=250, le=2000)
    nav: float = Field(1_000_000, ge=1_000, le=1e10)
    signal: str = "ewmac"
    target_vol: float = Field(0.20, gt=0.01, le=1.0)
    max_leverage: float = Field(2.0, ge=0.25, le=10)
    allow_short: bool = True
    rebalance_days: int = Field(1, ge=1, le=30)
    fee_bps: float = Field(10.0, ge=0, le=200)
    slippage_bps: float = Field(2.0, ge=0, le=200)
    band_pct: float = Field(0.25, ge=0, le=20, description="skip trades smaller than this % of NAV")
    lot_method: Literal["FIFO", "LIFO"] = "FIFO"


@router.post("/blotter/run")
async def blotter(req: BlotterRequest):
    if req.signal not in A.TREND_SIGNALS:
        raise HTTPException(400, f"signal must be one of {list(A.TREND_SIGNALS)}")
    symbols = list(dict.fromkeys(s.upper() for s in req.symbols))
    if not 2 <= len(symbols) <= 30:
        raise HTTPException(422, "choose between 2 and 30 markets")
    loaded = await asyncio.gather(*(load_bars(s, "1d", req.lookback_days) for s in symbols))
    bars = {}
    for s, (df, _) in zip(symbols, loaded):
        if df.is_empty():
            raise HTTPException(404, f"no data for {s}")
        bars[s] = df
    closes = align_closes(bars).drop_nulls()
    if closes.height < 250:
        raise HTTPException(422, "need at least ~250 overlapping daily bars")
    specs = await I.specs_for(symbols)
    res = await asyncio.to_thread(
        run_blotter, closes, specs, nav0=req.nav, signal=req.signal, target_vol=req.target_vol,
        max_leverage=req.max_leverage, allow_short=req.allow_short, rebalance_days=req.rebalance_days,
        fee_bps=req.fee_bps, slippage_bps=req.slippage_bps, band_pct=req.band_pct, lot_method=req.lot_method)
    res["spec_sources"] = {s: specs[s].get("source") for s in symbols}
    return res


# ------------------------------------------------------------------ ticks
@router.get("/ticks/coverage")
async def tick_coverage():
    return {"symbols": settings.tick_symbols, "retention_hours": settings.tick_retention_hours,
            "coverage": await asyncio.to_thread(TK.coverage)}


@router.get("/ticks/summary")
async def tick_summary(symbol: str = "BTCUSDT", minutes: int = Query(60, ge=5, le=1440),
                       bucket: Literal["10s", "30s", "1m", "5m"] = "1m"):
    df = await asyncio.to_thread(TK.read_ticks, symbol.upper(), minutes)
    res = await asyncio.to_thread(TK.tick_analytics, df, bucket)
    return {"symbol": symbol.upper(), "minutes": minutes, **res}


@router.post("/ticks/run")
async def tick_run():
    task = asyncio.create_task(TK.run_once())
    _background.add(task)
    task.add_done_callback(_background.discard)
    return {"ok": True}
