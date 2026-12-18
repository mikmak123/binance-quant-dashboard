from __future__ import annotations

import asyncio

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, field_validator

from .. import analytics as A
from ..config import settings
from ..data import align_closes, load_bars

router = APIRouter(prefix="/api", tags=["analysis"])


class PortfolioRequest(BaseModel):
    weights: dict[str, float] = Field(
        default_factory=lambda: {"BTCUSDT": 0.4, "ETHUSDT": 0.25, "SOLUSDT": 0.15, "BNBUSDT": 0.1, "LINKUSDT": 0.1})
    interval: str = "1d"
    lookback_days: int = Field(365, ge=30, le=1500)
    portfolio_value: float = Field(1_000_000, gt=0)
    var_horizon: int = Field(1, ge=1, le=30)
    shocks: list[float] = Field(default_factory=lambda: [-0.3, -0.2, -0.1, 0.1, 0.2])
    mc_horizon: int = Field(30, ge=5, le=365)
    mc_paths: int = Field(2000, ge=100, le=20000)

    @field_validator("weights")
    @classmethod
    def _check(cls, v: dict[str, float]) -> dict[str, float]:
        v = {k.upper(): float(w) for k, w in v.items() if w}
        if not 1 <= len(v) <= 20:
            raise ValueError("choose between 1 and 20 assets")
        return v

    @field_validator("interval")
    @classmethod
    def _interval(cls, v: str) -> str:
        if v not in ("1h", "4h", "1d"):
            raise ValueError("interval must be 1h, 4h or 1d")
        return v


@router.post("/risk/portfolio")
async def portfolio(req: PortfolioRequest):
    benchmark = settings.benchmark
    symbols = list(dict.fromkeys(list(req.weights) + [benchmark]))
    loaded = await asyncio.gather(*(load_bars(s, req.interval, req.lookback_days) for s in symbols))
    bars, sources = {}, {}
    for s, (df, meta) in zip(symbols, loaded):
        if df.is_empty():
            raise HTTPException(404, f"no data for {s}")
        bars[s] = df
        sources[s] = meta
    frame = align_closes(bars).drop_nulls()  # inner join on time -> common history only
    if frame.height < 30:
        raise HTTPException(422, "not enough overlapping history across the selected assets")
    ppy = A.periods_per_year(req.interval)
    asset_cols = [s for s in symbols if s in req.weights]
    # benchmark included in the frame for beta, but only weighted assets enter the portfolio
    report = A.portfolio_risk(frame, req.weights, benchmark, ppy, var_horizon=req.var_horizon,
                              portfolio_value=req.portfolio_value)
    if benchmark not in req.weights:
        idx = report["symbols"].index(benchmark)
        report["assets"] = [a for a in report["assets"] if a["symbol"] != benchmark]
        report["correlation"] = [[v for j, v in enumerate(row) if j != idx]
                                 for i, row in enumerate(report["correlation"]) if i != idx]
        report["timeline"]["benchmark_equity"] = report["timeline"]["assets_equity"].pop(benchmark)
        report["symbols"] = asset_cols
    else:
        report["timeline"]["benchmark_equity"] = report["timeline"]["assets_equity"][benchmark]

    rets = A.returns_frame(frame.select("time", *asset_cols))
    report["scenarios"] = A.scenario_shock(report["assets"], req.weights, req.shocks, req.portfolio_value)
    report["monte_carlo"] = A.monte_carlo(rets, req.weights, req.mc_horizon, req.mc_paths, req.portfolio_value)
    report["portfolio_value"] = req.portfolio_value
    report["interval"] = req.interval
    report["data_sources"] = sources
    return report


class BacktestRequest(BaseModel):
    symbol: str = "BTCUSDT"
    interval: str = "1d"
    lookback_days: int = Field(730, ge=30, le=1500)
    strategy: str = "sma_cross"
    params: dict[str, float] = Field(default_factory=dict)
    fee_bps: float = Field(10.0, ge=0, le=200)
    allow_short: bool = False


@router.get("/backtest/strategies")
def strategies():
    return A.STRATEGIES


@router.post("/backtest")
async def run_backtest(req: BacktestRequest):
    if req.strategy not in A.STRATEGIES:
        raise HTTPException(400, f"unknown strategy; choose one of {list(A.STRATEGIES)}")
    if req.interval not in ("15m", "1h", "4h", "1d"):
        raise HTTPException(400, "interval must be one of 15m, 1h, 4h, 1d")
    df, meta = await load_bars(req.symbol.upper(), req.interval, req.lookback_days)
    if len(df) < 60:
        raise HTTPException(422, "not enough history for a meaningful backtest")
    try:
        result = A.backtest(df, req.strategy, req.params, req.interval, req.fee_bps, req.allow_short)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    result["symbol"] = req.symbol.upper()
    result["interval"] = req.interval
    result["data_source"] = meta
    return result


class TrendPortfolioRequest(BaseModel):
    symbols: list[str] = Field(default_factory=lambda: list(settings.universe))
    lookback_days: int = Field(730, ge=250, le=2000)
    signal: str = "ewmac"
    target_vol: float = Field(0.20, gt=0.01, le=1.0)
    max_leverage: float = Field(2.0, ge=0.25, le=10)
    fee_bps: float = Field(10.0, ge=0, le=200)
    allow_short: bool = True
    rebalance_days: int = Field(1, ge=1, le=30)


@router.get("/cta/signals")
def trend_signals():
    return A.TREND_SIGNALS


@router.post("/cta/backtest")
async def trend_backtest(req: TrendPortfolioRequest):
    if req.signal not in A.TREND_SIGNALS:
        raise HTTPException(400, f"signal must be one of {list(A.TREND_SIGNALS)}")
    symbols = list(dict.fromkeys(s.upper() for s in req.symbols))
    if not 2 <= len(symbols) <= 30:
        raise HTTPException(422, "choose between 2 and 30 markets")
    bench = settings.benchmark
    load = list(dict.fromkeys(symbols + [bench]))
    loaded = await asyncio.gather(*(load_bars(s, "1d", req.lookback_days) for s in load))
    bars, sources = {}, {}
    for s, (df, meta) in zip(load, loaded):
        if df.is_empty():
            raise HTTPException(404, f"no data for {s}")
        bars[s] = df
        sources[s] = meta
    frame = align_closes(bars).drop_nulls()
    if frame.height < 250:
        raise HTTPException(422, "need at least ~250 overlapping daily bars (some markets may have listed recently)")
    trade = frame.select("time", *symbols)
    try:
        res = A.trend_portfolio(trade, req.signal, req.target_vol, req.max_leverage, req.fee_bps,
                                req.allow_short, req.rebalance_days, benchmark=bench, bench_close=frame[bench])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    res["benchmark"] = bench
    res["data_sources"] = sources
    return res
