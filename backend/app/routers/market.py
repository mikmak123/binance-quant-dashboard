from __future__ import annotations

import math

import numpy as np
import polars as pl
from fastapi import APIRouter, Query

from .. import analytics as A
from ..binance import gateway
from ..simulator import INTERVAL_MS

router = APIRouter(prefix="/api/market", tags=["market"])

STABLES = {"USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "EUR", "AEUR", "USDE", "XUSD", "PAXG", "USD1", "BFUSD"}
LEVERAGED = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")


def _usable(t: dict, quote: str) -> bool:
    s = t["symbol"]
    if not s.endswith(quote) or s.endswith(LEVERAGED):
        return False
    base = s[: -len(quote)]
    return base not in STABLES and float(t.get("quoteVolume") or 0) > 0 and float(t.get("lastPrice") or 0) > 0


def _clean(t: dict) -> dict:
    return {
        "symbol": t["symbol"],
        "last": float(t["lastPrice"]),
        "change_pct": float(t["priceChangePercent"]),
        "high": float(t["highPrice"]),
        "low": float(t["lowPrice"]),
        "quote_volume": float(t["quoteVolume"]),
        "trades": int(t.get("count") or 0),
        "range_pct": (float(t["highPrice"]) / float(t["lowPrice"]) - 1) * 100 if float(t["lowPrice"]) else None,
        "spread_bps": (
            (float(t["askPrice"]) - float(t["bidPrice"])) / float(t["lastPrice"]) * 1e4
            if t.get("askPrice") and float(t.get("bidPrice") or 0) > 0 else None
        ),
    }


@router.get("/overview")
async def overview(quote: str = "USDT", top: int = Query(30, le=200)):
    tickers = [_clean(t) for t in await gateway.ticker_24h() if _usable(t, quote.upper())]
    tickers.sort(key=lambda x: -x["quote_volume"])
    liquid = [t for t in tickers if t["quote_volume"] >= 5e6] or tickers
    total_qv = sum(t["quote_volume"] for t in tickers)
    top_n = tickers[:top]
    # Volume concentration (HHI) - how dominated is trading by a few pairs?
    shares = np.array([t["quote_volume"] / total_qv for t in tickers]) if total_qv else np.array([])
    by_sym = {t["symbol"]: t for t in tickers}
    vw_change = (sum(t["change_pct"] * t["quote_volume"] for t in top_n) /
                 max(sum(t["quote_volume"] for t in top_n), 1))
    return {
        "source": gateway.active_endpoint,
        "quote": quote.upper(),
        "pairs": len(tickers),
        "total_quote_volume": total_qv,
        "advancers": sum(1 for t in tickers if t["change_pct"] > 0),
        "decliners": sum(1 for t in tickers if t["change_pct"] < 0),
        "volume_weighted_change_pct": vw_change,
        "hhi": float((shares**2).sum()) if len(shares) else None,
        "top10_share": float(shares[:10].sum()) if len(shares) else None,
        "btc": by_sym.get(f"BTC{quote.upper()}"),
        "eth": by_sym.get(f"ETH{quote.upper()}"),
        "top": top_n,
        "gainers": sorted([t for t in liquid if t["change_pct"] > 0], key=lambda x: -x["change_pct"])[:8],
        "losers": sorted([t for t in liquid if t["change_pct"] < 0], key=lambda x: x["change_pct"])[:8],
    }


@router.get("/symbols")
async def symbols(quote: str = "USDT", limit: int = Query(300, le=2000)):
    tickers = [t for t in await gateway.ticker_24h() if _usable(t, quote.upper())]
    tickers.sort(key=lambda t: -float(t["quoteVolume"]))
    return [t["symbol"] for t in tickers[:limit]]


@router.get("/klines")
async def klines(symbol: str = "BTCUSDT", interval: str = "1h", limit: int = Query(500, ge=50, le=1000)):
    symbol = symbol.upper()
    rows = await gateway.klines(symbol, interval, limit=limit)
    df = A.add_indicators(A.klines_to_df(rows))
    if df.is_empty():
        return {"symbol": symbol, "interval": interval, "source": gateway.active_endpoint, "time": [], "stats": {}}
    ppy = A.periods_per_year(interval)
    # one Polars pass for the summary statistics
    st = df.select(
        last=pl.col("close").last(),
        window_return=pl.col("close").last() / pl.col("close").first() - 1,
        vol=pl.col("close").pct_change().std() * math.sqrt(ppy),
        vol20=pl.col("close").pct_change().tail(20).std() * math.sqrt(ppy),
        atr_pct=pl.col("atr14").last() / pl.col("close").last(),
        rsi14=pl.col("rsi14").last(),
        sma50=pl.col("sma50").last(),
        quote_volume=pl.col("quote_volume").sum(),
    ).row(0, named=True)
    cols = ["open", "high", "low", "close", "volume", "sma20", "sma50", "ema21", "bb_upper",
            "bb_lower", "rsi14", "macd", "macd_signal", "macd_hist", "vwap"]
    return {
        "symbol": symbol, "interval": interval, "source": gateway.active_endpoint,
        "time": df["time"].to_list(),
        **{c: A.to_list(df[c], 8) for c in cols},
        "stats": {
            "last": A._f(st["last"], 8),
            "window_return": A._f(st["window_return"]),
            "realized_vol_ann": A._f(st["vol"]),
            "realized_vol_ann_last20": A._f(st["vol20"]),
            "atr_pct": A._f(st["atr_pct"]),
            "rsi14": A._f(st["rsi14"], 2),
            "above_sma50": bool(st["last"] > st["sma50"]) if st["sma50"] is not None else None,
            "max_drawdown": A._f(A.drawdown(df["close"]).min()),
            "quote_volume": A._f(st["quote_volume"], 0),
        },
    }


@router.get("/orderbook")
async def orderbook(symbol: str = "BTCUSDT", limit: int = Query(100, le=5000),
                    notionals: str = "10000,100000,500000,1000000"):
    nots = [float(x) for x in notionals.split(",") if x.strip()]
    depth = await gateway.depth(symbol.upper(), limit)
    ob = A.orderbook_analytics(depth, nots)
    from .. import instruments as I
    spec = (await I.specs_for([symbol.upper()]))[symbol.upper()]
    if ob.get("mid"):
        for row in ob["impact"]:
            row["order"] = I.check_order(row["notional"] / ob["mid"], ob["mid"], spec)
    return {"symbol": symbol.upper(), "source": gateway.active_endpoint, "spec": spec, **ob}


@router.get("/funding")
async def funding(symbol: str = "BTCUSDT", days: int = Query(90, ge=7, le=730)):
    """Perp funding history via the futures source chain (live API -> public archive -> sim)."""
    from ..futures import FUNDINGS_PER_YEAR, futures
    await futures.probe()
    if futures.mode == "unavailable":
        return {"available": False, "symbol": symbol.upper(), "reason": futures.reason}
    try:
        df = await futures.funding(symbol.upper(), days)
    except Exception as exc:
        return {"available": False, "symbol": symbol.upper(), "reason": f"no funding data: {exc}"}
    if df.is_empty():
        return {"available": False, "symbol": symbol.upper(), "reason": "no perpetual contract / no funding history"}
    rates = df["rate"].to_numpy()
    return {
        "available": True, "symbol": symbol.upper(), "source": futures.mode,
        "time": df["time"].to_list(),
        "rate": [float(r) for r in rates],
        "last": float(rates[-1]),
        "annualized_last": float(rates[-1] * FUNDINGS_PER_YEAR),
        "annualized_mean": float(rates.mean() * FUNDINGS_PER_YEAR),
        "positive_share": float((rates > 0).mean()),
    }


@router.get("/intervals")
def intervals():
    return list(INTERVAL_MS)
