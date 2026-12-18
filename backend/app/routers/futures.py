from __future__ import annotations

import math

import polars as pl
from fastapi import APIRouter, HTTPException, Query

from ..config import settings
from ..data import load_bars
from ..futures import FUNDINGS_PER_YEAR, futures, oi_regime

router = APIRouter(prefix="/api/futures", tags=["futures"])


def _clean(v):
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return v
    return None if math.isnan(f) or math.isinf(f) else f


def _lst(s: pl.Series) -> list:
    return [_clean(v) for v in s.to_numpy()]


@router.get("/status")
async def status():
    await futures.probe()
    return futures.status()


@router.get("/overview")
async def overview(symbol: str = "BTCUSDT", days: int = Query(180, ge=30, le=730)):
    symbol = symbol.upper()
    await futures.probe()
    if futures.mode == "unavailable":
        return {"available": False, **futures.status()}
    try:
        perp = await futures.perp_daily(symbol, days)
        funding = await futures.funding(symbol, days)
        pos = await futures.positioning(symbol, 30)
        snapshot = await futures.live_snapshot(symbol)
        term = await futures.term_structure(symbol)
    except Exception as exc:
        raise HTTPException(502, f"futures data for {symbol} unavailable: {exc}") from exc
    if perp.is_empty():
        raise HTTPException(404, f"no perpetual futures data for {symbol} (not listed on Binance USD-M?)")

    spot_df, spot_meta = await load_bars(symbol, "1d", days)
    merged = (perp.join(spot_df.select("time", spot="close"), on="time", how="left")
                  .with_columns(basis_bps=(pl.col("close") / pl.col("spot") - 1) * 1e4))
    f = funding.with_columns(ann_7d=pl.col("rate").rolling_mean(21, min_samples=3) * FUNDINGS_PER_YEAR)
    rates = f["rate"].to_numpy()

    # 7-day price vs open-interest change -> positioning regime
    closes = merged["close"].to_numpy()
    price_chg = float(closes[-1] / closes[-8] - 1) if len(closes) > 8 else None
    oi = pos["oi_value"].drop_nulls().drop_nans().to_numpy()
    oi_chg = float(oi[-1] / oi[-43] - 1) if len(oi) > 42 else None
    basis = merged["basis_bps"].drop_nulls().drop_nans()

    def last(col: str) -> float | None:
        v = pos[col].drop_nulls().drop_nans()
        return _clean(v[-1]) if len(v) else None

    return {
        "available": True, **futures.status(), "symbol": symbol,
        "spot_source": spot_meta["source"],
        "as_of": int(perp["time"][-1]),
        "snapshot": snapshot,
        "summary": {
            "perp_close": _clean(closes[-1]),
            "basis_bps": _clean(basis[-1]) if len(basis) else None,
            "basis_bps_30d_avg": _clean(basis.tail(30).mean()) if len(basis) else None,
            "funding_last": _clean(rates[-1]) if len(rates) else None,
            "funding_last_ann": _clean(rates[-1] * FUNDINGS_PER_YEAR) if len(rates) else None,
            "funding_7d_ann": _clean(rates[-21:].mean() * FUNDINGS_PER_YEAR) if len(rates) else None,
            "funding_30d_ann": _clean(rates[-90:].mean() * FUNDINGS_PER_YEAR) if len(rates) else None,
            "funding_positive_share": _clean((rates > 0).mean()) if len(rates) else None,
            "funding_as_of": int(f["time"][-1]) if f.height else None,
            "oi_value": _clean(oi[-1]) if len(oi) else None,
            "oi_change_7d": _clean(oi_chg),
            "price_change_7d": _clean(price_chg),
            "regime": oi_regime(price_chg, oi_chg),
            "ls_ratio": last("ls_ratio"),
            "top_ls_ratio": last("top_ls_ratio"),
        },
        "prices": {"time": merged["time"].to_list(), "perp": _lst(merged["close"]),
                   "spot": _lst(merged["spot"]), "basis_bps": _lst(merged["basis_bps"]),
                   "perp_quote_volume": _lst(merged["quote_volume"])},
        "funding": {"time": f["time"].to_list(), "rate": _lst(f["rate"]), "ann_7d": _lst(f["ann_7d"])},
        "positioning": {"time": pos["time"].to_list(), **{c: _lst(pos[c]) for c in
                        ("oi", "oi_value", "ls_ratio", "top_ls_ratio", "taker_ratio")}},
        "term_structure": term,
    }


@router.get("/carry")
async def carry():
    await futures.probe()
    if futures.mode == "unavailable":
        return {"available": False, **futures.status()}
    rows = await futures.carry_snapshot(settings.universe)
    rows.sort(key=lambda r: -(r["funding_7d_ann"] or 0))
    return {"available": True, **futures.status(), "rows": rows}
