"""Bar loading with a warehouse-first strategy.

Analytics read from Postgres when the ingestion pipeline already covers the requested
window (fast, consistent, respects human 'bad bar' flags). Otherwise they fall back to the
Binance API so any listed symbol still works.

Warehouse reads go straight into Polars via `pl.read_database` on the SQLAlchemy engine,
and the bad-bar exclusion is an anti-join rather than a Python loop.
"""
from __future__ import annotations

import asyncio
import time

import polars as pl
from sqlalchemy import select

from . import db
from .analytics import BAR_COLUMNS, empty_bars, klines_to_df
from .binance import gateway
from .simulator import INTERVAL_MS

BAR_SCHEMA = {"time": pl.Int64, "open": pl.Float64, "high": pl.Float64, "low": pl.Float64, "close": pl.Float64,
              "volume": pl.Float64, "quote_volume": pl.Float64, "trades": pl.Int64}


def read_bars(symbol: str, interval: str, start_ms: int | None = None) -> pl.DataFrame:
    """All stored bars for symbol/interval (optionally from start_ms), as a typed bars frame."""
    k = db.klines
    q = (select(k.c.open_time.label("time"), k.c.open, k.c.high, k.c.low, k.c.close, k.c.volume,
                k.c.quote_volume, k.c.trades)
         .where(k.c.symbol == symbol, k.c.interval == interval))
    if start_ms is not None:
        q = q.where(k.c.open_time >= start_ms)
    with db.engine().connect() as conn:
        df = pl.read_database(q.order_by(k.c.open_time), connection=conn, schema_overrides=BAR_SCHEMA)
    return df.select(BAR_COLUMNS) if df.height else empty_bars()


def read_flags(symbol: str, interval: str, flag: str | None = None) -> pl.DataFrame:
    f = db.data_flags
    q = select(f.c.open_time.label("time"), f.c.flag, f.c.note, f.c.created_at).where(
        f.c.symbol == symbol, f.c.interval == interval)
    if flag:
        q = q.where(f.c.flag == flag)
    with db.engine().connect() as conn:
        return pl.read_database(q.order_by(f.c.open_time.desc()), connection=conn,
                                schema_overrides={"time": pl.Int64, "flag": pl.String, "note": pl.String})


def _load_from_db(symbol: str, interval: str, start_ms: int) -> tuple[pl.DataFrame, int]:
    bars = read_bars(symbol, interval, start_ms)
    if bars.is_empty():
        return bars, 0
    bad = read_flags(symbol, interval, "bad").select("time")
    kept = bars.join(bad, on="time", how="anti")  # drop bars an analyst flagged as bad
    return kept, bars.height - kept.height


async def load_bars(symbol: str, interval: str, lookback_days: int) -> tuple[pl.DataFrame, dict]:
    step = INTERVAL_MS[interval]
    now = int(time.time() * 1000)
    start = now - lookback_days * 86_400_000
    expected = (now - start) // step

    df, n_bad = await asyncio.to_thread(_load_from_db, symbol, interval, start)
    # Use the warehouse if it covers >=95% of the window and is fresh (last bar within ~3 steps)
    if df.height >= 0.95 * expected and df["time"].max() >= now - 3 * step:
        return df, {"source": "warehouse", "excluded_bad_bars": n_bad, "rows": df.height}

    rows = await gateway.klines_range(symbol, interval, start)
    return klines_to_df(rows), {"source": gateway.active_endpoint, "excluded_bad_bars": 0, "rows": len(rows)}


def align_closes(frames: dict[str, pl.DataFrame]) -> pl.DataFrame:
    """Inner-join several bars frames on time -> `time` + one close column per symbol."""
    out: pl.DataFrame | None = None
    for sym, df in frames.items():
        c = df.select("time", pl.col("close").alias(sym))
        out = c if out is None else out.join(c, on="time", how="inner")
    return (out if out is not None else pl.DataFrame({"time": []})).sort("time")
