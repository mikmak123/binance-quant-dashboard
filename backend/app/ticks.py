"""Tick data: ingestion of Binance aggregated trades and intraday microstructure analytics.

Storage: a rolling window (TICK_RETENTION_HOURS) for a few liquid markets (TICK_SYMBOLS).
Ingestion pages forward by aggregate-trade id, so it never misses or duplicates a trade, and
falls back to a <=1h time-window query only to find the starting id on first run.

Analytics (all Polars):
* time bars resampled from ticks (group_by_dynamic): OHLC, VWAP, buy/sell volume, trade count
* order-flow imbalance (OFI) and its relation to same-bucket and next-bucket returns
* Kyle's lambda: price impact per $1M of net aggressive flow (OLS of return on signed notional)
* volatility signature: realised vol vs sampling interval (microstructure noise inflates it at
  high frequency, the classic reason quants sample at 1-5 minutes)
* trade-size distribution and the largest prints
"""
from __future__ import annotations

import asyncio
import logging
import math
import time

import numpy as np
import polars as pl
from sqlalchemy import func, select

from . import db
from .analytics import _f
from .binance import BinanceError, Unreachable, gateway
from .config import settings
from .simulator import sim_agg_trades, simulator

log = logging.getLogger(__name__)
_status: dict[str, dict] = {}
_lock = asyncio.Lock()


# ------------------------------------------------------------------ ingestion
def _last_trade(symbol: str) -> tuple[int | None, int | None, float | None]:
    t = db.agg_trades
    with db.engine().connect() as conn:
        row = conn.execute(select(t.c.agg_id, t.c.time, t.c.price).where(t.c.symbol == symbol)
                           .order_by(t.c.agg_id.desc()).limit(1)).first()
    return (row[0], row[1], row[2]) if row else (None, None, None)


def _prune(cutoff_ms: int) -> int:
    t = db.agg_trades
    with db.engine().begin() as conn:
        return conn.execute(t.delete().where(t.c.time < cutoff_ms)).rowcount or 0


def _purge_source(keep_sim: bool) -> None:
    """Never mix simulated and real ticks (same rule as the bar warehouse)."""
    t = db.agg_trades
    with db.engine().begin() as conn:
        cond = t.c.source != "simulator" if keep_sim else t.c.source == "simulator"
        conn.execute(t.delete().where(cond))


async def ingest_symbol(symbol: str) -> dict:
    now = int(time.time() * 1000)
    last_id, last_time, last_px = await asyncio.to_thread(_last_trade, symbol)
    inserted = 0
    if gateway.mode == "sim":
        start = last_time + 1 if last_time else now - settings.tick_backfill_minutes * 60_000
        trades = sim_agg_trades(symbol, start, now, (last_id or 1_000_000) + 1, last_px or simulator.last_price(symbol))
        inserted = await asyncio.to_thread(db.insert_agg_trades, symbol, trades, "simulator")
        return {"symbol": symbol, "inserted": inserted, "caught_up": True}

    source = gateway.active_endpoint
    if last_id is None:
        # first run: find the first trade id at the backfill start (time-window query)
        start = now - settings.tick_backfill_minutes * 60_000
        first = await gateway.agg_trades(symbol, start_time=start, end_time=min(start + 3_600_000, now), limit=1)
        if not first:
            return {"symbol": symbol, "inserted": 0, "caught_up": True}
        next_id = int(first[0]["a"])
    else:
        next_id = last_id + 1
    caught_up = False
    for _ in range(settings.tick_max_pages_per_run):
        batch = await gateway.agg_trades(symbol, from_id=next_id, limit=1000)
        if not batch:
            caught_up = True
            break
        inserted += await asyncio.to_thread(db.insert_agg_trades, symbol, batch, source)
        next_id = int(batch[-1]["a"]) + 1
        if len(batch) < 1000:
            caught_up = True
            break
        await asyncio.sleep(0.05)  # stay well inside Binance's request-weight budget
    return {"symbol": symbol, "inserted": inserted, "caught_up": caught_up}


async def run_once() -> dict:
    if _lock.locked():
        return {"status": "skipped"}
    async with _lock:
        await asyncio.to_thread(_purge_source, gateway.mode == "sim")
        results = []
        for sym in settings.tick_symbols:
            try:
                r = await ingest_symbol(sym)
            except (BinanceError, Unreachable) as exc:
                r = {"symbol": sym, "inserted": 0, "error": getattr(exc, "message", str(exc))}
            except Exception as exc:
                log.exception("tick ingest failed for %s", sym)
                r = {"symbol": sym, "inserted": 0, "error": f"{type(exc).__name__}: {exc}"}
            r["at"] = int(time.time() * 1000)
            _status[sym] = r
            results.append(r)
        pruned = await asyncio.to_thread(_prune, int(time.time() * 1000) - settings.tick_retention_hours * 3_600_000)
        return {"status": "ok", "results": results, "pruned": pruned}


async def tick_loop(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await run_once()
        except Exception:
            log.exception("tick loop crashed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.tick_interval_seconds)
        except asyncio.TimeoutError:
            pass


def coverage() -> list[dict]:
    t = db.agg_trades
    with db.engine().connect() as conn:
        rows = conn.execute(select(t.c.symbol, func.count(), func.min(t.c.time), func.max(t.c.time), func.max(t.c.source))
                            .group_by(t.c.symbol).order_by(t.c.symbol)).all()
    now = int(time.time() * 1000)
    return [{"symbol": s, "trades": n, "first": lo, "last": hi, "source": src,
             "lag_seconds": round((now - hi) / 1000, 1) if hi else None,
             "last_run": _status.get(s)} for s, n, lo, hi, src in rows]


def read_ticks(symbol: str, minutes: int) -> pl.DataFrame:
    t = db.agg_trades
    start = int(time.time() * 1000) - minutes * 60_000
    q = (select(t.c.time, t.c.price, t.c.qty, t.c.is_buyer_maker)
         .where(t.c.symbol == symbol, t.c.time >= start).order_by(t.c.agg_id))
    with db.engine().connect() as conn:
        return pl.read_database(q, connection=conn, schema_overrides={
            "time": pl.Int64, "price": pl.Float64, "qty": pl.Float64, "is_buyer_maker": pl.Boolean})


# ------------------------------------------------------------------ analytics
BUCKETS = {"10s": 10, "30s": 30, "1m": 60, "5m": 300}


def _ols(x: np.ndarray, y: np.ndarray) -> tuple[float | None, float | None, float | None]:
    """slope, t-stat, R^2 of y = a + b x."""
    m = ~(np.isnan(x) | np.isnan(y))
    x, y = x[m], y[m]
    if len(x) < 10 or x.var() == 0:
        return None, None, None
    b, a = np.polyfit(x, y, 1)
    resid = y - (a + b * x)
    se = math.sqrt(resid.var(ddof=2) / (x.var(ddof=0) * len(x))) if len(x) > 2 else float("nan")
    r2 = 1 - resid.var() / y.var() if y.var() > 0 else None
    return float(b), float(b / se) if se else None, r2


def tick_analytics(ticks: pl.DataFrame, bucket: str = "1m") -> dict:
    if ticks.height < 20:
        return {"trades": ticks.height, "enough_data": False}
    secs = BUCKETS[bucket]
    t = (ticks.sort("time")
              .with_columns(dt=pl.from_epoch("time", time_unit="ms"),
                            notional=pl.col("price") * pl.col("qty"),
                            # aggressor side: buyer is maker => a seller hit the bid
                            sign=pl.when(pl.col("is_buyer_maker")).then(-1.0).otherwise(1.0))
              .with_columns(signed_notional=pl.col("sign") * pl.col("notional")))

    # ---- time bars from ticks
    bars = (t.group_by_dynamic("dt", every=f"{secs}s", closed="left", label="left")
             .agg(open=pl.col("price").first(), high=pl.col("price").max(), low=pl.col("price").min(),
                  close=pl.col("price").last(), volume=pl.col("qty").sum(), notional=pl.col("notional").sum(),
                  buy_notional=pl.col("notional").filter(pl.col("sign") > 0).sum(),
                  sell_notional=pl.col("notional").filter(pl.col("sign") < 0).sum(),
                  signed_notional=pl.col("signed_notional").sum(), trades=pl.len())
             .with_columns(vwap=pl.col("notional") / pl.col("volume"),
                           ofi=pl.col("signed_notional") / pl.col("notional"),
                           ret_bps=(pl.col("close").log() - pl.col("close").log().shift(1)) * 1e4,
                           intensity=pl.col("trades") / secs)
             .with_columns(next_ret_bps=pl.col("ret_bps").shift(-1))
             .with_columns(time=pl.col("dt").dt.epoch("ms")))

    ofi, ret, nxt = (bars[c].to_numpy() for c in ("ofi", "ret_bps", "next_ret_bps"))
    flow_m = bars["signed_notional"].to_numpy() / 1e6
    lam, lam_t, lam_r2 = _ols(flow_m, ret)

    def corr(a: np.ndarray, b: np.ndarray) -> float | None:
        m = ~(np.isnan(a) | np.isnan(b))
        return float(np.corrcoef(a[m], b[m])[0, 1]) if m.sum() > 10 and a[m].std() and b[m].std() else None

    # ---- volatility signature plot: realised vol vs sampling interval
    span_s = max((t["time"][-1] - t["time"][0]) / 1000, 1)
    signature = []
    for s in (1, 5, 10, 30, 60, 120, 300):
        if span_s / s < 10:
            continue
        sampled = (t.group_by_dynamic("dt", every=f"{s}s").agg(pl.col("price").last())
                    .with_columns(r=pl.col("price").log().diff()))
        r = sampled["r"].drop_nulls().to_numpy()
        if len(r) < 5:
            continue
        ann = math.sqrt((r**2).sum() * (365 * 86_400 / span_s))
        signature.append({"seconds": s, "realized_vol_ann": _f(ann, 4), "n": len(r)})

    # ---- trade-size distribution (log10 notional bins) and largest prints
    notional = t["notional"].to_numpy()
    edges = np.arange(math.floor(math.log10(max(notional.min(), 1e-2))), math.ceil(math.log10(notional.max())) + 0.25, 0.25)
    hist, _ = np.histogram(np.log10(np.maximum(notional, 1e-2)), bins=edges)
    p99 = float(np.percentile(notional, 99))
    large = (t.filter(pl.col("notional") >= p99).sort("time", descending=True).head(40)
              .select("time", "price", "qty", "notional", side=pl.when(pl.col("sign") > 0).then(pl.lit("buy")).otherwise(pl.lit("sell"))))

    summary = t.select(
        first=pl.col("time").first(), last=pl.col("time").last(),
        vwap=pl.col("notional").sum() / pl.col("qty").sum(),
        twap=pl.col("price").mean(),
        last_price=pl.col("price").last(),
        buy_share=pl.col("notional").filter(pl.col("sign") > 0).sum() / pl.col("notional").sum(),
        net_flow=pl.col("signed_notional").sum(),
        total_notional=pl.col("notional").sum(),
        median_trade=pl.col("notional").median(),
        mean_trade=pl.col("notional").mean(),
    ).row(0, named=True)

    def col(name: str, nd: int = 6) -> list:
        return [_f(v, nd) for v in bars[name].to_numpy()]

    return {
        "enough_data": True, "trades": t.height, "bucket": bucket, "bucket_seconds": secs,
        "summary": {**{k: _f(v, 8) for k, v in summary.items() if k not in ("first", "last")},
                    "first": summary["first"], "last": summary["last"],
                    "trades_per_second": _f(t.height / span_s, 3), "p99_trade": _f(p99, 2)},
        "impact": {"kyle_lambda_bps_per_musd": _f(lam, 4), "t_stat": _f(lam_t, 2), "r2": _f(lam_r2, 3),
                   "ofi_ret_corr_same": _f(corr(ofi, ret), 3), "ofi_ret_corr_next": _f(corr(ofi, nxt), 3)},
        "bars": {"time": bars["time"].to_list(), "open": col("open", 8), "high": col("high", 8), "low": col("low", 8),
                 "close": col("close", 8), "vwap": col("vwap", 8), "buy_notional": col("buy_notional", 0),
                 "sell_notional": col("sell_notional", 0), "ofi": col("ofi", 4), "ret_bps": col("ret_bps", 3),
                 "intensity": col("intensity", 3), "trades": bars["trades"].to_list()},
        "scatter": [[_f(x, 4), _f(y, 3)] for x, y in zip(flow_m, ret) if not (np.isnan(x) or np.isnan(y))][-400:],
        "signature": signature,
        "size_hist": {"log10_edges": [round(float(e), 2) for e in edges], "counts": hist.tolist()},
        "large_trades": [{k: (_f(v, 8) if isinstance(v, float) else v) for k, v in r.items()} for r in large.iter_rows(named=True)],
    }
