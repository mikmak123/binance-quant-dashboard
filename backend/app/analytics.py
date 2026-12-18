"""Quant analytics: pure functions over Polars (+ NumPy for linear algebra), no I/O.

Keeping these side-effect-free makes them trivially unit-testable (see tests/) and lets the
same code run against live API data, Postgres history, or simulated data.

Data conventions
* A *bars* frame is a Polars DataFrame with columns
  time (Int64, epoch ms UTC), open, high, low, close, volume, quote_volume, trades.
* A *closes* frame has a `time` column plus one Float64 column per symbol.
* Column-wise maths is written as Polars expressions (rolling / EWM / diff / joins);
  covariance, matrix products and the few inherently sequential loops use NumPy.

Finance conventions
* Crypto trades 24/7, so annualisation uses 365 days (not 252).
* Returns are simple returns unless noted; log returns are used where additivity matters.
* Signals are always applied on the *next* bar (shift(1)) to avoid look-ahead bias.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import polars as pl

from .simulator import INTERVAL_MS

DAY_MS = 86_400_000
BAR_COLUMNS = ["time", "open", "high", "low", "close", "volume", "quote_volume", "trades"]


# ---------------------------------------------------------------- helpers
def periods_per_year(interval: str) -> float:
    return 365 * DAY_MS / INTERVAL_MS[interval]


def empty_bars() -> pl.DataFrame:
    return pl.DataFrame(schema={"time": pl.Int64, "open": pl.Float64, "high": pl.Float64, "low": pl.Float64,
                                "close": pl.Float64, "volume": pl.Float64, "quote_volume": pl.Float64,
                                "trades": pl.Int64})


def klines_to_df(rows: list[list]) -> pl.DataFrame:
    """Binance kline arrays (strings) -> typed bars frame, sorted and de-duplicated by time."""
    if not rows:
        return empty_bars()
    raw = pl.DataFrame(
        {
            "time": [int(r[0]) for r in rows],
            "open": [r[1] for r in rows], "high": [r[2] for r in rows], "low": [r[3] for r in rows],
            "close": [r[4] for r in rows], "volume": [r[5] for r in rows],
            "quote_volume": [r[7] for r in rows], "trades": [int(r[8]) for r in rows],
        },
        schema_overrides={"time": pl.Int64, "trades": pl.Int64},
    )
    return (raw.with_columns(pl.col("open", "high", "low", "close", "volume", "quote_volume").cast(pl.Float64))
               .unique("time", keep="last").sort("time"))


def _f(x: Any, nd: int = 6) -> float | None:
    """JSON-safe float (None/NaN/inf -> None)."""
    if x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(v) or math.isinf(v):
        return None
    return round(v, nd)


def to_list(values: pl.Series | np.ndarray | list, nd: int = 6) -> list[float | None]:
    if isinstance(values, pl.Series):
        values = values.to_numpy()  # nulls -> NaN for float series
    return [_f(v, nd) for v in values]


def series_to_list(values, nd: int = 6) -> list[float | None]:  # backwards-compatible name
    return to_list(values, nd)


def _np(s: pl.Series | np.ndarray) -> np.ndarray:
    return s.cast(pl.Float64).to_numpy() if isinstance(s, pl.Series) else np.asarray(s, dtype=float)


# ---------------------------------------------------------------- indicators (Polars expressions)
def rsi_expr(col: pl.Expr, n: int = 14) -> pl.Expr:
    """Wilder's RSI."""
    delta = col.diff()
    gain = delta.clip(lower_bound=0).ewm_mean(alpha=1 / n, adjust=False, min_samples=n, ignore_nulls=True)
    loss = (-delta).clip(lower_bound=0).ewm_mean(alpha=1 / n, adjust=False, min_samples=n, ignore_nulls=True)
    return (pl.when(gain.is_null()).then(None)
              .when(loss == 0).then(100.0)
              .otherwise(100 - 100 / (1 + gain / loss)))


def rsi(close: pl.Series | np.ndarray, n: int = 14) -> pl.Series:
    s = close if isinstance(close, pl.Series) else pl.Series("close", close)
    return pl.select(rsi_expr(pl.lit(s), n)).to_series().alias("rsi")


def atr_expr(n: int = 14) -> pl.Expr:
    prev = pl.col("close").shift(1)
    tr = pl.max_horizontal(pl.col("high") - pl.col("low"), (pl.col("high") - prev).abs(), (pl.col("low") - prev).abs())
    return tr.ewm_mean(alpha=1 / n, adjust=False, min_samples=n, ignore_nulls=True)


def add_indicators(df: pl.DataFrame) -> pl.DataFrame:
    c = pl.col("close")
    ema12, ema26 = c.ewm_mean(span=12, adjust=False), c.ewm_mean(span=26, adjust=False)
    typical = (pl.col("high") + pl.col("low") + c) / 3
    out = df.with_columns(
        sma20=c.rolling_mean(20),
        sma50=c.rolling_mean(50),
        ema21=c.ewm_mean(span=21, adjust=False),
        _std20=c.rolling_std(20),
        rsi14=rsi_expr(c, 14),
        macd=ema12 - ema26,
        atr14=atr_expr(14),
        # VWAP over the visible window (session VWAP is ill-defined for a 24/7 market)
        vwap=(typical * pl.col("volume")).cum_sum() / pl.col("volume").cum_sum(),
    )
    return out.with_columns(
        bb_upper=pl.col("sma20") + 2 * pl.col("_std20"),
        bb_lower=pl.col("sma20") - 2 * pl.col("_std20"),
        macd_signal=pl.col("macd").ewm_mean(span=9, adjust=False),
    ).with_columns(macd_hist=pl.col("macd") - pl.col("macd_signal")).drop("_std20")


# ---------------------------------------------------------------- performance
def drawdown(equity: pl.Series | np.ndarray) -> np.ndarray:
    e = _np(equity)
    return e / np.fmax.accumulate(e) - 1


def perf_metrics(returns: pl.Series | np.ndarray, ppy: float) -> dict[str, float | None]:
    r = _np(returns)
    r = r[~np.isnan(r)]
    if len(r) < 2:
        return {}
    equity = np.cumprod(1 + r)
    total = equity[-1] - 1
    years = len(r) / ppy
    cagr = equity[-1] ** (1 / years) - 1 if years > 0 and equity[-1] > 0 else None
    vol = r.std(ddof=1) * math.sqrt(ppy)
    mean_ann = r.mean() * ppy
    neg = r[r < 0]
    downside = neg.std(ddof=1) * math.sqrt(ppy) if len(neg) > 1 else float("nan")
    mdd = drawdown(equity).min()
    var95, var99 = -np.percentile(r, 5), -np.percentile(r, 1)
    tail95, tail99 = r[r <= -var95], r[r <= -var99]
    s = pl.Series(r)
    return {
        "total_return": _f(total),
        "cagr": _f(cagr),
        "ann_return": _f(mean_ann),
        "ann_vol": _f(vol),
        "sharpe": _f(mean_ann / vol if vol else None, 3),
        "sortino": _f(mean_ann / downside if downside and not math.isnan(downside) else None, 3),
        "max_drawdown": _f(mdd),
        "calmar": _f(cagr / abs(mdd) if cagr is not None and mdd < 0 else None, 3),
        "skew": _f(s.skew(bias=False), 3),
        "kurtosis": _f(s.kurtosis(fisher=True, bias=False), 3),
        "hit_rate": _f((r > 0).mean(), 4),
        "best_period": _f(r.max()),
        "worst_period": _f(r.min()),
        "var_95": _f(var95),
        "var_99": _f(var99),
        "cvar_95": _f(-tail95.mean() if len(tail95) else None),
        "cvar_99": _f(-tail99.mean() if len(tail99) else None),
        "periods": int(len(r)),
    }


def returns_frame(closes: pl.DataFrame) -> pl.DataFrame:
    """Close prices -> simple returns per symbol (first row dropped, rows with gaps removed)."""
    syms = [c for c in closes.columns if c != "time"]
    return (closes.drop_nulls().sort("time")
                  .with_columns([pl.col(s).pct_change() for s in syms])
                  .slice(1).drop_nulls())


# ---------------------------------------------------------------- portfolio risk
def portfolio_risk(closes: pl.DataFrame, weights: dict[str, float], benchmark: str,
                   ppy: float, rolling_window: int = 30, var_horizon: int = 1,
                   portfolio_value: float = 1_000_000) -> dict[str, Any]:
    """Risk report for a fixed-weight (rebalanced each period) portfolio.

    closes: `time` + one close column per symbol, already aligned on a common time index.
    """
    rets = returns_frame(closes)
    symbols = [c for c in rets.columns if c != "time"]
    R = rets.select(symbols).to_numpy()
    times = rets["time"].to_list()
    w = np.array([weights.get(s, 0.0) for s in symbols], dtype=float)
    gross = np.abs(w).sum()
    if gross == 0:
        raise ValueError("weights sum to zero")
    w = w / gross  # normalise gross exposure to 100%
    port = R @ w

    bench = R[:, symbols.index(benchmark)] if benchmark in symbols else None
    cov = np.cov(R, rowvar=False, ddof=1)
    port_var = float(w @ cov @ w)
    port_sigma = math.sqrt(port_var) if port_var > 0 else 0.0

    # Euler risk decomposition: share of portfolio variance contributed by each asset.
    mrc = cov @ w / port_sigma if port_sigma else np.zeros_like(w)
    risk_contrib = w * mrc / port_sigma if port_sigma else np.zeros_like(w)

    def beta(x: np.ndarray) -> float | None:
        if bench is None or bench.var(ddof=1) == 0:
            return None
        return float(np.cov(x, bench, ddof=1)[0, 1] / bench.var(ddof=1))

    assets = [{"symbol": s, "weight": _f(w[i], 4), "beta": _f(beta(R[:, i]), 3),
               "risk_contribution": _f(risk_contrib[i], 4), **perf_metrics(R[:, i], ppy)}
              for i, s in enumerate(symbols)]

    # VaR at the requested horizon (sqrt-time scaling for parametric; overlapping sums for historical)
    z95, z99 = 1.6448536, 2.3263479
    mu = port.mean()
    h = max(1, int(var_horizon))
    hist = port if h == 1 else np.expm1(np.convolve(np.log1p(port), np.ones(h), mode="valid"))
    p5, p1 = np.percentile(hist, 5), np.percentile(hist, 1)
    var = {
        "horizon_periods": h,
        "historical_95": _f(-p5),
        "historical_99": _f(-p1),
        "parametric_95": _f(-(mu * h - z95 * port_sigma * math.sqrt(h))),
        "parametric_99": _f(-(mu * h - z99 * port_sigma * math.sqrt(h))),
        "cvar_95": _f(-hist[hist <= p5].mean()),
        "cvar_99": _f(-hist[hist <= p1].mean()),
    }
    var["dollar_historical_95"] = _f(-p5 * portfolio_value, 0)
    var["dollar_historical_99"] = _f(-p1 * portfolio_value, 0)

    port_equity = np.cumprod(1 + port)
    rolling_vol = pl.Series(port).rolling_std(rolling_window) * math.sqrt(ppy)
    stress = []
    if bench is not None:
        for i in np.argsort(bench)[:5]:
            stress.append({"time": int(times[i]), "benchmark": _f(bench[i]), "portfolio": _f(port[i])})

    return {
        "symbols": symbols,
        "benchmark": benchmark,
        "start": int(times[0]),
        "end": int(times[-1]),
        "portfolio": {**perf_metrics(port, ppy), "beta": _f(beta(port), 3)},
        "assets": assets,
        "var": var,
        "correlation": [[_f(v, 3) for v in row] for row in np.corrcoef(R, rowvar=False)],
        "timeline": {
            "time": times,
            "portfolio_equity": to_list(port_equity),
            "portfolio_drawdown": to_list(drawdown(port_equity)),
            "portfolio_rolling_vol": to_list(rolling_vol),
            "assets_equity": {s: to_list(np.cumprod(1 + R[:, i])) for i, s in enumerate(symbols)},
        },
        "stress_days": stress,
    }


def scenario_shock(assets: list[dict], weights: dict[str, float], shocks: list[float],
                   portfolio_value: float) -> list[dict]:
    """Beta-implied P&L for a set of benchmark moves (linear, first-order)."""
    gross = sum(abs(v) for v in weights.values()) or 1
    out = []
    for shock in shocks:
        rows, total = [], 0.0
        for a in assets:
            wt = weights.get(a["symbol"], 0) / gross
            move = (a["beta"] or 0) * shock
            pnl = wt * move * portfolio_value
            total += pnl
            rows.append({"symbol": a["symbol"], "move": _f(move), "pnl": _f(pnl, 0)})
        out.append({"shock": shock, "portfolio_pnl": _f(total, 0),
                    "portfolio_move": _f(total / portfolio_value), "assets": rows})
    return out


def monte_carlo(rets: pl.DataFrame, weights: dict[str, float], horizon: int, n_paths: int,
                portfolio_value: float, seed: int = 7) -> dict[str, Any]:
    """Bootstrap simulation: resample whole historical *rows* (dates) so cross-asset
    correlation and fat tails are preserved without assuming normality."""
    rng = np.random.default_rng(seed)
    symbols = [c for c in rets.columns if c != "time"]
    w = np.array([weights.get(s, 0.0) for s in symbols])
    w = w / (np.abs(w).sum() or 1)
    port = rets.select(symbols).to_numpy() @ w
    draws = rng.integers(0, len(port), size=(n_paths, horizon))
    paths = np.cumprod(1 + port[draws], axis=1) * portfolio_value
    pct = {str(p): [_f(v, 0) for v in np.percentile(paths, p, axis=0)] for p in (5, 25, 50, 75, 95)}
    final = paths[:, -1]
    return {
        "horizon": horizon,
        "n_paths": n_paths,
        "percentiles": pct,
        "sample_paths": [[_f(v, 0) for v in paths[i]] for i in range(min(20, n_paths))],
        "prob_loss": _f((final < portfolio_value).mean(), 4),
        "expected_value": _f(final.mean(), 0),
        "var_95": _f(portfolio_value - np.percentile(final, 5), 0),
        "var_99": _f(portfolio_value - np.percentile(final, 1), 0),
    }


# ---------------------------------------------------------------- backtesting
STRATEGIES = {
    "sma_cross": {"label": "SMA crossover (trend)", "params": {"fast": 20, "slow": 50}},
    "rsi_reversion": {"label": "RSI mean reversion", "params": {"period": 14, "lower": 30, "upper": 55}},
    "breakout": {"label": "Donchian breakout (momentum)", "params": {"entry": 20, "exit": 10}},
}


def _signals(df: pl.DataFrame, strategy: str, p: dict[str, float], allow_short: bool) -> np.ndarray:
    """Target position per bar (-1/0/+1) using information up to and including that bar."""
    if strategy == "sma_cross":
        fast, slow = int(p["fast"]), int(p["slow"])
        if fast >= slow:
            raise ValueError("fast window must be shorter than slow window")
        x = df.select(f=pl.col("close").rolling_mean(fast), s=pl.col("close").rolling_mean(slow))
        f, s = _np(x["f"]), _np(x["s"])
        pos = np.where(f > s, 1.0, -1.0 if allow_short else 0.0)
        return np.where(np.isnan(s), 0.0, pos)

    if strategy == "rsi_reversion":
        r = _np(rsi(df["close"], int(p["period"])))
        lower, upper = float(p["lower"]), float(p["upper"])
        state, out = 0.0, np.zeros(len(r))
        for i, v in enumerate(r):          # stateful entry/exit rules: a loop is the clearest form
            if not np.isnan(v):
                if state <= 0 and v < lower:
                    state = 1.0
                elif state == 1.0 and v > upper:
                    state = 0.0
                if allow_short:
                    if state == 0.0 and v > 100 - lower:
                        state = -1.0
                    elif state == -1.0 and v < 100 - upper:
                        state = 0.0
            out[i] = state
        return out

    if strategy == "breakout":
        n_in, n_out = int(p["entry"]), int(p["exit"])
        ch = df.select(
            c=pl.col("close"),
            hi=pl.col("high").rolling_max(n_in).shift(1), lo=pl.col("low").rolling_min(n_out).shift(1),
            lo_in=pl.col("low").rolling_min(n_in).shift(1), hi_out=pl.col("high").rolling_max(n_out).shift(1),
        )
        c, hi, lo, lo_in, hi_out = (_np(ch[k]) for k in ("c", "hi", "lo", "lo_in", "hi_out"))
        state, out = 0.0, np.zeros(len(c))
        for i in range(len(c)):
            if state == 0:
                if not np.isnan(hi[i]) and c[i] > hi[i]:
                    state = 1.0
                elif allow_short and not np.isnan(lo_in[i]) and c[i] < lo_in[i]:
                    state = -1.0
            elif state == 1 and not np.isnan(lo[i]) and c[i] < lo[i]:
                state = 0.0
            elif state == -1 and not np.isnan(hi_out[i]) and c[i] > hi_out[i]:
                state = 0.0
            out[i] = state
        return out
    raise ValueError(f"unknown strategy {strategy}")


def backtest(df: pl.DataFrame, strategy: str, params: dict[str, float], interval: str,
             fee_bps: float = 10.0, allow_short: bool = False) -> dict[str, Any]:
    """Vectorised single-asset backtest. Signal computed on bar t's close, position held
    from bar t+1 (no look-ahead). Fees charged on every change in position (turnover)."""
    merged = {**STRATEGIES[strategy]["params"], **(params or {})} if strategy in STRATEGIES else params
    sig = _signals(df, strategy, merged, allow_short)
    pos = np.concatenate([[0.0], sig[:-1]])                       # trade on the next bar
    closes = _np(df["close"])
    ret = np.concatenate([[0.0], closes[1:] / closes[:-1] - 1])
    turnover = np.abs(np.diff(pos, prepend=0.0))
    strat = pos * ret - turnover * fee_bps / 10_000
    equity = np.cumprod(1 + strat)
    bh = np.cumprod(1 + ret)
    ppy = periods_per_year(interval)
    times = df["time"].to_list()

    # Trade list from position changes
    trades, entry = [], None
    for i in range(len(pos)):
        prev = pos[i - 1] if i else 0.0
        if pos[i] != prev:
            if entry is not None:
                ei, side = entry
                trades.append({"side": "long" if side > 0 else "short", "entry_time": times[ei],
                               "entry_price": _f(closes[ei - 1]), "exit_time": times[i],
                               "exit_price": _f(closes[i - 1]),
                               "return": _f((closes[i - 1] / closes[ei - 1] - 1) * side), "bars": i - ei})
                entry = None
            if pos[i] != 0:
                entry = (i, pos[i])
    if entry is not None:
        ei, side = entry
        trades.append({"side": "long" if side > 0 else "short", "entry_time": times[ei],
                       "entry_price": _f(closes[ei - 1]), "exit_time": None, "exit_price": None,
                       "return": _f((closes[-1] / closes[ei - 1] - 1) * side), "bars": len(pos) - ei, "open": True})

    closed = [t for t in trades if t["return"] is not None and not t.get("open")]
    wins = [t for t in closed if t["return"] > 0]
    stats = perf_metrics(strat[1:], ppy)
    stats.update({
        "trades": len(trades),
        "win_rate": _f(len(wins) / len(closed), 4) if closed else None,
        "avg_trade": _f(np.mean([t["return"] for t in closed])) if closed else None,
        "exposure": _f((pos != 0).mean(), 4),
        "turnover_ann": _f(turnover.sum() / (len(pos) / ppy), 2),
        "fees_paid": _f((turnover * fee_bps / 10_000).sum()),
    })
    return {
        "strategy": strategy, "params": merged, "fee_bps": fee_bps, "allow_short": allow_short,
        "metrics": stats,
        "benchmark_metrics": perf_metrics(ret[1:], ppy),
        "timeline": {
            "time": times,
            "close": to_list(closes),
            "equity": to_list(equity),
            "buy_hold": to_list(bh),
            "drawdown": to_list(drawdown(equity)),
            "position": to_list(pos, 0),
        },
        "trades": trades[-200:],
    }


# ---------------------------------------------------------------- order book
def orderbook_analytics(depth: dict, notionals: list[float] | None = None,
                        bands_bps: tuple[int, ...] = (10, 25, 50, 100)) -> dict[str, Any]:
    bids = np.array([[float(p), float(q)] for p, q in depth.get("bids", [])]) if depth.get("bids") else np.empty((0, 2))
    asks = np.array([[float(p), float(q)] for p, q in depth.get("asks", [])]) if depth.get("asks") else np.empty((0, 2))
    if not len(bids) or not len(asks):
        return {"error": "empty book"}
    bb, bq = bids[0]
    ba, aq = asks[0]
    mid = (bb + ba) / 2
    spread = ba - bb
    microprice = (ba * bq + bb * aq) / (bq + aq)

    def imbalance(n: int) -> float:
        b, a = bids[:n, 1].sum(), asks[:n, 1].sum()
        return float((b - a) / (b + a)) if b + a else 0.0

    bands = []
    for bps in bands_bps:
        bid_depth = float((bids[bids[:, 0] >= mid * (1 - bps / 1e4)].prod(axis=1)).sum())
        ask_depth = float((asks[asks[:, 0] <= mid * (1 + bps / 1e4)].prod(axis=1)).sum())
        bands.append({"bps": bps, "bid_notional": _f(bid_depth, 0), "ask_notional": _f(ask_depth, 0)})

    def walk(levels: np.ndarray, notional: float) -> dict[str, Any]:
        remaining, cost, qty, used = notional, 0.0, 0.0, 0
        for px, q in levels:
            take = min(remaining, px * q)
            cost += take
            qty += take / px
            remaining -= take
            used += 1
            if remaining <= 1e-9:
                break
        if qty == 0:
            return {"filled": False, "notional": notional}
        avg = cost / qty
        return {"notional": notional, "avg_price": _f(avg, 8), "levels": used,
                "filled": bool(remaining <= 1e-9), "unfilled_notional": _f(max(remaining, 0), 2),
                "slippage_bps": _f(abs(avg / mid - 1) * 1e4, 2)}

    impact = [{"notional": n, "buy": walk(asks, n), "sell": walk(bids, n)}
              for n in (notionals or [10_000, 100_000, 500_000, 1_000_000])]

    return {
        "best_bid": _f(bb, 8), "best_ask": _f(ba, 8), "bid_qty": _f(bq), "ask_qty": _f(aq),
        "mid": _f(mid, 8), "spread": _f(spread, 8), "spread_bps": _f(spread / mid * 1e4, 3),
        "microprice": _f(microprice, 8),
        "imbalance_top5": _f(imbalance(5), 4), "imbalance_top20": _f(imbalance(20), 4),
        "depth_bands": bands,
        "impact": impact,
        "curve": {
            "bids": [[_f(p, 8), _f(c, 6)] for p, c in zip(bids[:, 0], np.cumsum(bids[:, 1]))],
            "asks": [[_f(p, 8), _f(c, 6)] for p, c in zip(asks[:, 0], np.cumsum(asks[:, 1]))],
        },
    }


# ---------------------------------------------------------------- data quality
def data_quality(df: pl.DataFrame, interval: str, flags: dict[int, str] | None = None,
                 z_threshold: float = 6.0, stale_bars: int = 5) -> dict[str, Any]:
    """Validation checks a data/ops team would run before trusting a price series.
    Expects a bars frame (time, open, high, low, close, volume) in stored order."""
    flags = flags or {}
    step = INTERVAL_MS[interval]
    issues: list[dict[str, Any]] = []
    if df.is_empty():
        return {"rows": 0, "issues": [], "score": None, "summary": {}}

    t = df["time"].to_numpy()

    # 1) duplicates & gaps in the time index
    for ot in df.filter(pl.col("time").is_duplicated())["time"].unique().to_list():
        issues.append({"type": "duplicate", "severity": "high", "open_time": int(ot), "detail": "duplicate timestamp"})
    gaps = (df.select("time").unique().sort("time")
              .with_columns(missing=(pl.col("time").diff() // step - 1))
              .filter(pl.col("missing") > 0))
    for row in gaps.iter_rows(named=True):
        start = row["time"] - (row["missing"] * step)
        issues.append({"type": "gap", "severity": "high" if row["missing"] > 3 else "medium", "open_time": int(start),
                       "detail": f"{row['missing']} missing bar(s) from "
                                 f"{np.datetime64(int(start), 'ms').astype('datetime64[m]')} UTC"})

    # 2) OHLC integrity, 3) zero volume, 4) robust return outliers - all as one Polars pass
    lr = pl.col("close").log().diff()
    med = lr.rolling_median(60, min_samples=20)
    mad = (lr - med).abs().rolling_median(60, min_samples=20) * 1.4826
    checks = df.with_columns(
        bad_ohlc=(pl.col("high") < pl.max_horizontal("open", "close") - 1e-12)
                 | (pl.col("low") > pl.min_horizontal("open", "close") + 1e-12)
                 | (pl.col("low") <= 0) | (pl.col("high") < pl.col("low")),
        lr=lr,
        z=(lr - med) / pl.when(mad > 0).then(mad).otherwise(None),
    )
    for r in checks.filter(pl.col("bad_ohlc")).iter_rows(named=True):
        issues.append({"type": "ohlc_integrity", "severity": "high", "open_time": int(r["time"]),
                       "detail": f"O={r['open']:.6g} H={r['high']:.6g} L={r['low']:.6g} C={r['close']:.6g}"})
    for r in checks.filter(pl.col("volume") <= 0).iter_rows(named=True):
        issues.append({"type": "zero_volume", "severity": "low", "open_time": int(r["time"]), "detail": "no volume traded"})
    for r in checks.filter(pl.col("z").abs() > z_threshold).iter_rows(named=True):
        issues.append({"type": "return_outlier", "severity": "medium", "open_time": int(r["time"]),
                       "detail": f"log return {r['lr']:+.2%} (robust z={r['z']:.1f})"})

    # 5) stale prices: runs of identical closes
    c = df["close"].to_numpy()
    run = 0
    for i in range(1, len(c)):
        run = run + 1 if c[i] == c[i - 1] else 0
        if run == stale_bars:
            issues.append({"type": "stale_price", "severity": "medium", "open_time": int(t[i]),
                           "detail": f"close unchanged for {stale_bars}+ bars"})

    # apply human overrides
    for iss in issues:
        iss["flag"] = flags.get(iss["open_time"])
    open_issues = [i for i in issues if i["flag"] != "good"]

    expected = int((t.max() - t.min()) // step) + 1
    completeness = len(np.unique(t)) / expected if expected else 1.0
    penalty = sum({"high": 3, "medium": 1, "low": 0.25}[i["severity"]] for i in open_issues)
    summary: dict[str, int] = {}
    for i in open_issues:
        summary[i["type"]] = summary.get(i["type"], 0) + 1
    return {
        "rows": int(df.height), "expected_rows": expected,
        "completeness": _f(completeness, 4), "score": _f(max(0.0, 100 * completeness - penalty), 1),
        "first": int(t.min()), "last": int(t.max()),
        "summary": summary, "issues": sorted(issues, key=lambda x: -x["open_time"]),
        "bad_flags": sum(1 for f in flags.values() if f == "bad"),
    }


# ---------------------------------------------------------------- CTA-style trend portfolio
TREND_SIGNALS = {
    "tsmom": "Time-series momentum: sign of the 20/60/120-day return, averaged",
    "ewmac": "EWMA crossovers (8/32, 16/64, 32/128), volatility-normalised",
    "breakout": "Position within the 20/55/100-day price channel, averaged",
}


def _trend_expr(s: str, kind: str) -> pl.Expr:
    """Continuous forecast in [-1, 1] for one symbol column, from data up to each bar."""
    c = pl.col(s)
    if kind == "tsmom":
        # plain '+' (not sum_horizontal) so a missing lookback yields null, i.e. "no signal yet"
        return ((c / c.shift(20) - 1).sign() + (c / c.shift(60) - 1).sign() + (c / c.shift(120) - 1).sign()) / 3
    if kind == "ewmac":
        daily_vol = c.pct_change().ewm_std(span=36, min_samples=20, ignore_nulls=True)
        parts = [((c.ewm_mean(span=f, adjust=False) - c.ewm_mean(span=sl, adjust=False))
                  / (c * daily_vol) / 4).tanh()                  # squash: ~linear near 0, saturates at +/-1
                 for f, sl in ((8, 32), (16, 64), (32, 128))]
        return (parts[0] + parts[1] + parts[2]) / 3
    if kind == "breakout":
        parts = []
        for n in (20, 55, 100):
            hi, lo = c.rolling_max(n), c.rolling_min(n)
            half = (hi - lo) / 2
            parts.append(((c - (hi + lo) / 2) / pl.when(half > 0).then(half).otherwise(None)).clip(-1, 1))
        return (parts[0] + parts[1] + parts[2]) / 3
    raise ValueError(f"unknown signal {kind}")


def trend_signal(closes: pl.DataFrame, kind: str) -> pl.DataFrame:
    syms = [c for c in closes.columns if c != "time"]
    return closes.select("time", *[_trend_expr(s, kind).cast(pl.Float64).alias(s) for s in syms])


def trend_weights(closes: pl.DataFrame, signal: str = "ewmac", target_vol: float = 0.20,
                  max_leverage: float = 2.0, allow_short: bool = True, rebalance_days: int = 1,
                  vol_span: int = 60, cov_window: int = 90) -> dict[str, Any]:
    """Target weights (x NAV) per market per bar, set at that bar's close. Shared by the
    backtest and the paper-trading blotter so both trade exactly the same book."""
    closes = closes.drop_nulls().sort("time")
    syms = [c for c in closes.columns if c != "time"]
    ppy = 365
    n = len(syms)
    times = closes["time"].to_numpy()

    rets_df = closes.select([pl.col(s).pct_change() for s in syms])
    sigma_df = rets_df.select([(pl.col(s).ewm_std(span=vol_span, min_samples=20, ignore_nulls=True)
                                * math.sqrt(ppy)) for s in syms])
    sig_df = trend_signal(closes, signal).drop("time")
    if not allow_short:
        sig_df = sig_df.select([pl.col(s).clip(lower_bound=0) for s in syms])

    R = rets_df.to_numpy()                                  # T x N (row 0 = NaN)
    SIG = sig_df.to_numpy()
    SIGMA = sigma_df.to_numpy()
    W = SIG / n * target_vol / SIGMA                         # raw inverse-vol weights

    # portfolio-level vol targeting with a rolling covariance estimate (data up to t only)
    out = np.zeros_like(W)
    for t in range(len(W)):
        w = W[t]
        if t < cov_window or np.isnan(w).any():
            continue
        cov = np.cov(R[t - cov_window + 1: t + 1], rowvar=False) * ppy
        pv = float(w @ cov @ w)
        if pv <= 0:
            continue
        scale = target_vol / math.sqrt(pv)
        gross = np.abs(w).sum() * scale
        if gross > max_leverage:
            scale *= max_leverage / gross
        out[t] = w * scale
    if rebalance_days > 1:                                   # hold weights between rebalance dates
        for t in range(len(out)):
            if t % rebalance_days:
                out[t] = out[t - 1]
    return {"times": times, "symbols": syms, "weights": out, "signal": SIG, "sigma": SIGMA, "returns": R,
            "closes": closes.select(syms).to_numpy(), "first_live": cov_window}


def trend_portfolio(closes: pl.DataFrame, signal: str = "ewmac", target_vol: float = 0.20,
                    max_leverage: float = 2.0, fee_bps: float = 10.0, allow_short: bool = True,
                    rebalance_days: int = 1, vol_span: int = 60, cov_window: int = 90,
                    benchmark: str = "BTCUSDT", bench_close: pl.Series | None = None) -> dict[str, Any]:
    """Diversified trend following, sized the way managed-futures funds size positions.

    1. Each asset gets a forecast s_i in [-1, 1].
    2. Inverse-vol sizing: w_i = s_i / N * target_vol / sigma_i  (equal *risk* budget, not equal dollars).
    3. The whole book is rescaled so its ex-ante vol (rolling covariance) hits target_vol,
       subject to a gross-leverage cap.
    4. Weights are set at bar t's close and earn bar t+1's return (no look-ahead); fees on turnover.

    closes: daily `time` + one close column per traded market. bench_close is aligned to it.
    """
    closes = closes.drop_nulls().sort("time")
    syms = [c for c in closes.columns if c != "time"]
    if bench_close is None and benchmark in syms:
        bench_close = closes[benchmark]
    ppy = 365
    n = len(syms)
    tw = trend_weights(closes, signal, target_vol, max_leverage, allow_short, rebalance_days, vol_span, cov_window)
    times, out, SIG, SIGMA, R = tw["times"], tw["weights"], tw["signal"], tw["sigma"], tw["returns"]

    pos = np.vstack([np.zeros((1, n)), out[:-1]])            # trade on the next bar
    Rz = np.nan_to_num(R)
    turnover = np.abs(np.diff(pos, axis=0, prepend=np.zeros((1, n)))).sum(axis=1)
    asset_pnl = pos * Rz
    port = asset_pnl.sum(axis=1) - turnover * fee_bps / 10_000

    start = cov_window + 1                                   # first bar with a live position
    port, pos, asset_pnl, turnover, Rz, tt = port[start:], pos[start:], asset_pnl[start:], turnover[start:], Rz[start:], times[start:]
    br = None
    if bench_close is not None:
        b = _np(bench_close)
        br = np.concatenate([[np.nan], b[1:] / b[:-1] - 1])[start:]
    equity = np.cumprod(1 + port)

    # calendar-month returns (the table every CTA factsheet has), computed with a Polars group_by
    frame = pl.DataFrame({"time": tt, "strat": port, "bench": br if br is not None else np.full(len(tt), np.nan)})
    monthly_df = (frame.with_columns(dt=pl.from_epoch("time", time_unit="ms"))
                       .group_by(y=pl.col("dt").dt.year(), m=pl.col("dt").dt.month())
                       .agg((pl.col("strat") + 1).product() - 1, (pl.col("bench") + 1).product() - 1)
                       .sort("y", "m"))
    monthly_tbl: dict[str, dict[str, float | None]] = {}
    for row in monthly_df.iter_rows(named=True):
        monthly_tbl.setdefault(str(row["y"]), {})[str(row["m"])] = _f(row["strat"], 4)
    yearly = (frame.with_columns(y=pl.from_epoch("time", time_unit="ms").dt.year())
                   .group_by("y").agg((pl.col("strat") + 1).product() - 1).sort("y"))
    for y, v in yearly.iter_rows():
        monthly_tbl[str(y)]["year"] = _f(v, 4)

    # "crisis alpha": how did the strategy do in the benchmark's worst months?
    smile, crisis = [], {}
    if br is not None:
        both = monthly_df.select("bench", "strat").drop_nans().drop_nulls()
        smile = [[_f(a, 4), _f(b, 4)] for a, b in both.iter_rows()]
        if both.height >= 10:
            q20, q80 = both["bench"].quantile(0.2, "linear"), both["bench"].quantile(0.8, "linear")
            worst, best = both.filter(pl.col("bench") <= q20), both.filter(pl.col("bench") >= q80)
            crisis = {
                "worst_quintile_bench": _f(worst["bench"].mean(), 4),
                "worst_quintile_strategy": _f(worst["strat"].mean(), 4),
                "best_quintile_bench": _f(best["bench"].mean(), 4),
                "best_quintile_strategy": _f(best["strat"].mean(), 4),
                "monthly_correlation": _f(np.corrcoef(both["bench"].to_numpy(), both["strat"].to_numpy())[0, 1], 3),
            }

    weekly = np.arange(0, len(tt), 7)
    assets = [{
        "symbol": s,
        "pnl_contribution": _f(asset_pnl[:, i].sum(), 4),
        "current_weight": _f(out[-1, i], 4),
        "current_signal": _f(SIG[-1, i], 3),
        "vol": _f(SIGMA[-1, i], 4),
        "avg_abs_weight": _f(np.abs(pos[:, i]).mean(), 4),
        "long_share": _f((pos[:, i] > 0).mean(), 3),
    } for i, s in enumerate(syms)]
    realized = pl.Series(port).rolling_std(60) * math.sqrt(ppy)
    return {
        "signal": signal, "target_vol": target_vol, "max_leverage": max_leverage, "fee_bps": fee_bps,
        "allow_short": allow_short, "rebalance_days": rebalance_days, "symbols": syms,
        "metrics": {**perf_metrics(port, ppy),
                    "avg_gross_leverage": _f(np.abs(pos).sum(axis=1).mean(), 3),
                    "avg_net_exposure": _f(pos.sum(axis=1).mean(), 3),
                    "turnover_ann": _f(turnover.mean() * ppy, 2),
                    "fees_paid": _f((turnover * fee_bps / 10_000).sum(), 4),
                    "corr_to_benchmark": _f(np.corrcoef(port, br)[0, 1], 3) if br is not None else None},
        "benchmark_metrics": perf_metrics(br, ppy) if br is not None else {},
        "equal_weight_metrics": perf_metrics(Rz.mean(axis=1), ppy),
        "assets": sorted(assets, key=lambda a: -(a["pnl_contribution"] or 0)),
        "monthly": monthly_tbl,
        "smile": smile,
        "crisis": crisis,
        "timeline": {
            "time": tt.tolist(),
            "equity": to_list(equity),
            "benchmark": to_list(np.cumprod(1 + br)) if br is not None else None,
            "equal_weight": to_list(np.cumprod(1 + Rz.mean(axis=1))),
            "drawdown": to_list(drawdown(equity)),
            "realized_vol": to_list(realized),
            "gross_leverage": to_list(np.abs(pos).sum(axis=1), 4),
            "net_exposure": to_list(pos.sum(axis=1), 4),
        },
        "positions": {
            "time": tt[weekly].tolist(),
            "weights": {s: to_list(pos[weekly, i], 4) for i, s in enumerate(syms)},
        },
    }
