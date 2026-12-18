import pathlib

import numpy as np
import polars as pl
import pytest

from app import analytics as A
from app.simulator import MarketSimulator

DAY = 86_400_000


def _bars(prices) -> pl.DataFrame:
    p = np.asarray(prices, dtype=float)
    return pl.DataFrame({"time": np.arange(len(p), dtype=np.int64) * DAY, "open": p, "high": p * 1.01,
                         "low": p * 0.99, "close": p, "volume": np.ones(len(p)), "quote_volume": np.ones(len(p)),
                         "trades": np.ones(len(p), dtype=np.int64)})


def _universe(n_bars=900, syms=("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT")) -> pl.DataFrame:
    sim = MarketSimulator()
    out = None
    for s in syms:
        c = A.klines_to_df(sim.klines(s, "1d", limit=n_bars)).select("time", pl.col("close").alias(s))
        out = c if out is None else out.join(c, on="time")
    return out.sort("time")


def test_service_is_pandas_free():
    src = pathlib.Path(A.__file__).parent
    offenders = [p.name for p in src.rglob("*.py") if "import pandas" in p.read_text()]
    assert offenders == []


def test_klines_to_df_types_and_dedup():
    sim = MarketSimulator()
    rows = sim.klines("BTCUSDT", "1h", limit=50)
    df = A.klines_to_df(rows + rows[-3:])            # duplicated tail must be dropped
    assert df.height == 50 and df["time"].is_sorted() and df["time"].n_unique() == 50
    assert df.schema["close"] == pl.Float64 and df.schema["time"] == pl.Int64


def test_drawdown_and_metrics_known_values():
    dd = A.drawdown(pl.Series([100.0, 120.0, 90.0, 130.0, 65.0]))
    assert dd.min() == pytest.approx(65 / 130 - 1)
    m = A.perf_metrics(pl.Series([0.01] * 365), 365)
    assert m["total_return"] == pytest.approx(1.01**365 - 1, rel=1e-4)
    assert m["max_drawdown"] == 0
    assert m["hit_rate"] == 1


def test_rsi_bounds_and_extremes():
    up = pl.Series(np.linspace(1, 100, 100))
    assert A.rsi(up)[-1] == pytest.approx(100)
    noisy = pl.Series(100 + np.random.default_rng(0).normal(0, 1, 500).cumsum())
    r = A.rsi(noisy).drop_nulls()
    assert r.min() >= 0 and r.max() <= 100 and r.len() == 500 - 14


def test_indicators_match_hand_computation():
    df = A.add_indicators(_bars(np.arange(1, 101, dtype=float)))
    assert df["sma20"][-1] == pytest.approx(np.mean(np.arange(81, 101)))
    assert df["sma20"][18] is None and df["sma20"][19] == pytest.approx(10.5)
    assert df["bb_upper"][-1] > df["sma20"][-1] > df["bb_lower"][-1]


def test_backtest_no_lookahead():
    # Price jumps +50% on one bar. A strategy that is flat beforehand must not capture it.
    df = _bars([100.0] * 60 + [150.0] + [150.0] * 20)
    res = A.backtest(df, "breakout", {"entry": 20, "exit": 10}, "1d", fee_bps=0)
    # Breakout signal fires on the jump bar's close -> position starts the bar AFTER -> no gain
    assert res["metrics"]["total_return"] == pytest.approx(0, abs=1e-9)


def test_backtest_fees_reduce_returns():
    df = A.klines_to_df(MarketSimulator().klines("ETHUSDT", "1d", limit=600))
    free = A.backtest(df, "sma_cross", {"fast": 10, "slow": 30}, "1d", fee_bps=0)
    paid = A.backtest(df, "sma_cross", {"fast": 10, "slow": 30}, "1d", fee_bps=50)
    assert paid["metrics"]["total_return"] < free["metrics"]["total_return"]
    assert paid["metrics"]["trades"] == free["metrics"]["trades"] > 0


def test_portfolio_risk_contributions_sum_to_one():
    closes = _universe(400, ("BTCUSDT", "ETHUSDT", "SOLUSDT"))
    rep = A.portfolio_risk(closes, {"BTCUSDT": 0.5, "ETHUSDT": 0.3, "SOLUSDT": 0.2}, "BTCUSDT", 365)
    assert sum(a["risk_contribution"] for a in rep["assets"]) == pytest.approx(1, abs=1e-3)
    btc = next(a for a in rep["assets"] if a["symbol"] == "BTCUSDT")
    assert btc["beta"] == pytest.approx(1, abs=1e-6)
    assert rep["var"]["historical_99"] >= rep["var"]["historical_95"] > 0
    assert np.allclose(np.diag(np.array(rep["correlation"])), 1)


def test_orderbook_slippage_walks_levels():
    depth = {"bids": [["99", "1"], ["98", "1"]], "asks": [["101", "1"], ["102", "1"]]}
    ob = A.orderbook_analytics(depth, [101 + 51])  # consumes level 1 fully and half of level 2
    assert ob["mid"] == 100 and ob["spread_bps"] == pytest.approx(200)
    buy = ob["impact"][0]["buy"]
    assert buy["levels"] == 2 and buy["filled"]
    assert buy["avg_price"] == pytest.approx(152 / (1 + 51 / 102))
    assert not A.orderbook_analytics(depth, [1e6])["impact"][0]["buy"]["filled"]


def test_data_quality_detects_injected_problems():
    prices = 100 * np.exp(np.random.default_rng(1).normal(0, 0.01, 200).cumsum())
    df = _bars(prices)
    df = pl.concat([df.slice(0, 50), df.slice(53)])                            # gap of 3 bars
    df = df.with_row_index("i").with_columns(
        close=pl.when(pl.col("i") == 97).then(pl.col("close") * 1.8).otherwise(pl.col("close")),   # spike
        high=pl.when(pl.col("i") == 117).then(pl.col("low") * 0.5).otherwise(pl.col("high")),     # broken OHLC
        volume=pl.when(pl.col("i") == 147).then(0.0).otherwise(pl.col("volume")),                # no volume
    ).drop("i")
    rep = A.data_quality(df, "1d")
    kinds = rep["summary"]
    assert kinds.get("gap") == 1 and kinds.get("ohlc_integrity", 0) >= 1
    assert kinds.get("return_outlier", 0) >= 1 and kinds.get("zero_volume") == 1
    assert rep["completeness"] < 1
    gap = next(i for i in rep["issues"] if i["type"] == "gap")
    assert gap["open_time"] == 50 * DAY                                            # first missing bar
    rep2 = A.data_quality(df, "1d", {gap["open_time"]: "good"})                    # 'good' flag suppresses it
    assert "gap" not in rep2["summary"]


def test_monte_carlo_shapes():
    rets = pl.DataFrame({"A": np.random.default_rng(2).normal(0.001, 0.02, 300)})
    mc = A.monte_carlo(rets, {"A": 1}, 30, 500, 1_000_000)
    assert len(mc["percentiles"]["50"]) == 30
    assert mc["percentiles"]["5"][-1] < mc["percentiles"]["95"][-1]
    assert 0 <= mc["prob_loss"] <= 1


@pytest.mark.parametrize("signal", ["tsmom", "ewmac", "breakout"])
def test_trend_portfolio_hits_vol_target_and_respects_leverage_cap(signal):
    res = A.trend_portfolio(_universe(), signal, target_vol=0.20, max_leverage=2.0, fee_bps=0)
    # realised vol should land in the neighbourhood of the target (ex-ante estimate, so not exact)
    assert 0.10 < res["metrics"]["ann_vol"] < 0.32
    assert max(res["timeline"]["gross_leverage"]) <= 2.0 + 1e-9
    months = sum(len([k for k in v if k != "year"]) for v in res["monthly"].values())
    assert months >= 20 and len(res["smile"]) == months


def test_trend_portfolio_long_only_and_no_lookahead():
    closes = _universe()
    res = A.trend_portfolio(closes, "tsmom", allow_short=False)
    assert min(min(w for w in ws if w is not None) for ws in res["positions"]["weights"].values()) >= 0
    # Shock the final bar: positions (set from prior closes) must not change on that bar
    last = closes.height - 1
    shocked = closes.with_row_index("i").with_columns(
        [pl.when(pl.col("i") == last).then(pl.col(s) * 3).otherwise(pl.col(s)) for s in closes.columns if s != "time"]
    ).drop("i")
    a = A.trend_portfolio(closes, "tsmom")
    b = A.trend_portfolio(shocked, "tsmom")
    assert a["timeline"]["gross_leverage"][-1] == b["timeline"]["gross_leverage"][-1]
