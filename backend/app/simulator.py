"""Synthetic market data with the same shapes as Binance's REST/WS payloads.

Used only when Binance is unreachable (DATA_MODE=auto) or when explicitly requested
(DATA_MODE=sim). This lets a reviewer run the whole stack on a locked-down network
(corporate proxy, CI runner, airplane) and still exercise every screen. The UI shows a
clear "SIMULATED" banner whenever this source is active.

Returns follow a one-factor model: r_i = beta_i * market + idiosyncratic, so the
correlation / beta analytics produce realistic-looking structure.
"""
from __future__ import annotations

import math
import random
import threading
import time
import zlib

import numpy as np

INTERVAL_MS = {
    "1m": 60_000, "3m": 180_000, "5m": 300_000, "15m": 900_000, "30m": 1_800_000,
    "1h": 3_600_000, "2h": 7_200_000, "4h": 14_400_000, "6h": 21_600_000,
    "8h": 28_800_000, "12h": 43_200_000, "1d": 86_400_000, "3d": 259_200_000,
    "1w": 604_800_000,
}

# symbol: (start price, annualised vol, beta to the market factor, avg daily quote volume USD)
PROFILES: dict[str, tuple[float, float, float, float]] = {
    "BTCUSDT": (95_000, 0.50, 1.00, 2.0e9),
    "ETHUSDT": (3_400, 0.68, 1.15, 1.2e9),
    "SOLUSDT": (190, 0.95, 1.35, 6.0e8),
    "BNBUSDT": (680, 0.55, 0.85, 2.5e8),
    "XRPUSDT": (2.2, 0.90, 1.05, 4.0e8),
    "ADAUSDT": (0.9, 0.95, 1.20, 1.5e8),
    "DOGEUSDT": (0.32, 1.10, 1.30, 3.0e8),
    "AVAXUSDT": (38, 1.00, 1.30, 1.0e8),
    "LINKUSDT": (22, 0.95, 1.20, 1.0e8),
    "LTCUSDT": (105, 0.80, 1.00, 8.0e7),
    "DOTUSDT": (7.5, 0.95, 1.20, 6.0e7),
    "TRXUSDT": (0.25, 0.60, 0.60, 7.0e7),
    "PEPEUSDT": (0.000018, 1.40, 1.50, 2.0e8),
    "SUIUSDT": (4.1, 1.20, 1.40, 2.2e8),
    "ARBUSDT": (0.8, 1.10, 1.30, 6.0e7),
}
DEFAULT_PROFILE = (10.0, 0.9, 1.1, 5.0e7)
MARKET_VOL = 0.50  # annualised vol of the common factor
_YEAR_MS = 365 * 86_400_000


def _profile(symbol: str) -> tuple[float, float, float, float]:
    return PROFILES.get(symbol, DEFAULT_PROFILE)


class MarketSimulator:
    """Generates and caches bar series per (symbol, interval); extends them as time passes."""

    HISTORY_BARS = 1500

    def __init__(self) -> None:
        self._series: dict[tuple[str, str], list[list]] = {}
        self._factor: dict[str, dict[int, float]] = {}
        self._lock = threading.Lock()

    # ---------- bars ----------
    def _market_shock(self, interval: str, idx: int) -> float:
        cache = self._factor.setdefault(interval, {})
        if idx not in cache:
            rng = random.Random(zlib.crc32(f"MKT|{interval}|{idx}".encode()))
            cache[idx] = rng.gauss(0, 1)
        return cache[idx]

    def _make_bar(self, symbol: str, interval: str, idx: int, open_px: float) -> list:
        step = INTERVAL_MS[interval]
        _, vol, beta, adv = _profile(symbol)
        dt = step / _YEAR_MS
        rng = random.Random(zlib.crc32(f"{symbol}|{interval}|{idx}".encode()))
        sigma_m = MARKET_VOL * math.sqrt(dt)
        idio_vol = math.sqrt(max(vol**2 - (beta * MARKET_VOL) ** 2, 0.05**2))
        z_idio = rng.gauss(0, 1)
        # occasional fat-tailed jump
        if rng.random() < 0.01:
            z_idio *= 4
        r = beta * sigma_m * self._market_shock(interval, idx) + idio_vol * math.sqrt(dt) * z_idio
        close = open_px * math.exp(r)
        bar_sigma = vol * math.sqrt(dt)
        high = max(open_px, close) * math.exp(abs(rng.gauss(0, 0.6)) * bar_sigma)
        low = min(open_px, close) * math.exp(-abs(rng.gauss(0, 0.6)) * bar_sigma)
        quote_vol = adv * (step / 86_400_000) * rng.lognormvariate(0, 0.35) * (1 + 3 * abs(r) / max(bar_sigma, 1e-9))
        mid = (high + low + open_px + close) / 4
        base_vol = quote_vol / mid
        trades = int(quote_vol / 2_500) + 1
        open_time = idx * step
        return [
            open_time, f"{open_px:.8g}", f"{high:.8g}", f"{low:.8g}", f"{close:.8g}",
            f"{base_vol:.8g}", open_time + step - 1, f"{quote_vol:.8g}", trades,
            f"{base_vol * 0.5:.8g}", f"{quote_vol * 0.5:.8g}", "0",
        ]

    def _ensure(self, symbol: str, interval: str) -> list[list]:
        step = INTERVAL_MS[interval]
        now_idx = int(time.time() * 1000) // step
        key = (symbol, interval)
        series = self._series.get(key)
        if series is None:
            start_idx = now_idx - self.HISTORY_BARS + 1
            price = _profile(symbol)[0]
            # walk backwards-calibrated: generate then rescale so the last close ~= profile price
            series = []
            for i in range(start_idx, now_idx + 1):
                bar = self._make_bar(symbol, interval, i, price)
                series.append(bar)
                price = float(bar[4])
            scale = _profile(symbol)[0] / float(series[-1][4])
            for bar in series:
                for j in (1, 2, 3, 4):
                    bar[j] = f"{float(bar[j]) * scale:.8g}"
            self._series[key] = series
        last_idx = series[-1][0] // step
        while last_idx < now_idx:
            last_idx += 1
            series.append(self._make_bar(symbol, interval, last_idx, float(series[-1][4])))
        return series

    def klines(self, symbol: str, interval: str, start_time: int | None = None,
               end_time: int | None = None, limit: int = 500) -> list[list]:
        with self._lock:
            series = self._ensure(symbol, interval)
            rows = series
            if start_time is not None:
                rows = [b for b in rows if b[0] >= start_time]
            if end_time is not None:
                rows = [b for b in rows if b[0] <= end_time]
            if start_time is not None:
                return [list(b) for b in rows[:limit]]
            return [list(b) for b in rows[-limit:]]

    # ---------- tickers ----------
    def last_price(self, symbol: str) -> float:
        bars = self.klines(symbol, "1m", limit=1)
        base = float(bars[-1][4])
        # tiny intrabar jitter so the live screens visibly move
        return base * (1 + random.gauss(0, 0.0002))

    def ticker_24h(self, symbols: list[str] | None = None) -> list[dict]:
        out = []
        for sym in symbols or list(PROFILES):
            bars = self.klines(sym, "1h", limit=24)
            o = float(bars[0][1])
            c = float(bars[-1][4])
            hi = max(float(b[2]) for b in bars)
            lo = min(float(b[3]) for b in bars)
            vol = sum(float(b[5]) for b in bars)
            qvol = sum(float(b[7]) for b in bars)
            out.append({
                "symbol": sym, "openPrice": f"{o:.8g}", "lastPrice": f"{c:.8g}",
                "highPrice": f"{hi:.8g}", "lowPrice": f"{lo:.8g}",
                "priceChange": f"{c - o:.8g}", "priceChangePercent": f"{(c / o - 1) * 100:.3f}",
                "weightedAvgPrice": f"{qvol / vol:.8g}", "volume": f"{vol:.8g}",
                "quoteVolume": f"{qvol:.8g}", "count": sum(int(b[8]) for b in bars),
                "bidPrice": f"{c * 0.99995:.8g}", "askPrice": f"{c * 1.00005:.8g}",
            })
        return out

    # ---------- order book & trades ----------
    def depth(self, symbol: str, limit: int = 100) -> dict:
        mid = self.last_price(symbol)
        tick = mid * 0.00001
        adv = _profile(symbol)[3]
        rng = np.random.default_rng()
        bids, asks = [], []
        for i in range(limit):
            size_usd = adv / 20_000 * (1 + i * 0.08) * rng.lognormal(0, 0.6)
            bids.append([f"{mid - tick * (1 + i * rng.uniform(1, 3)) - tick * i:.8g}", f"{size_usd / mid:.6g}"])
            size_usd = adv / 20_000 * (1 + i * 0.08) * rng.lognormal(0, 0.6)
            asks.append([f"{mid + tick * (1 + i * rng.uniform(1, 3)) + tick * i:.8g}", f"{size_usd / mid:.6g}"])
        bids.sort(key=lambda x: -float(x[0]))
        asks.sort(key=lambda x: float(x[0]))
        return {"lastUpdateId": int(time.time() * 1000), "bids": bids, "asks": asks}

    def trade(self, symbol: str) -> dict:
        px = self.last_price(symbol)
        adv = _profile(symbol)[3]
        qty = adv / 5_000_000 * random.lognormvariate(0, 1.2) / px
        return {
            "e": "trade", "s": symbol, "p": f"{px:.8g}", "q": f"{qty:.6g}",
            "T": int(time.time() * 1000), "m": random.random() < 0.5,
        }

    def funding(self, symbol: str, limit: int = 100) -> list[dict]:
        now = int(time.time() * 1000) // 28_800_000 * 28_800_000
        rng = random.Random(zlib.crc32(f"FUND|{symbol}".encode()))
        level = 0.0001
        out = []
        for i in range(limit):
            level = 0.8 * level + 0.2 * 0.0001 + rng.gauss(0, 0.00004)
            out.append({"symbol": symbol, "fundingTime": now - (limit - 1 - i) * 28_800_000,
                        "fundingRate": f"{level:.8f}", "markPrice": ""})
        return out


simulator = MarketSimulator()


# ---------------------------------------------------------------- reference data & ticks
def sim_instrument_specs(symbol: str, market: str = "spot") -> dict:
    """Plausible exchange trading rules, scaled to the price level the way Binance sets them."""
    price = _profile(symbol)[0]
    mag = math.floor(math.log10(price))
    tick = 0.01 if price >= 10 else 10.0 ** max(-8, mag - 3)   # BTC/ETH/SOL 0.01, ADA 0.0001, PEPE 1e-8
    step = 10.0 ** math.floor(math.log10(1 / price))    # BTC -> 0.00001 (~$1 per lot step)
    if market == "usdm":
        step = max(step * 100, 0.001)                   # futures lots are coarser
        min_notional = 100.0 if symbol in ("BTCUSDT",) else 20.0 if symbol == "ETHUSDT" else 5.0
    else:
        min_notional = 5.0
    return {
        "symbol": symbol, "market": market, "base_asset": symbol.removesuffix("USDT"), "quote_asset": "USDT",
        "status": "TRADING", "tick_size": tick, "step_size": step, "min_qty": step, "max_qty": 9_000_000.0,
        "min_notional": min_notional, "contract_multiplier": 1.0,
        "contract_type": "PERPETUAL" if market == "usdm" else "SPOT", "delivery_date": None, "source": "simulator",
    }


def sim_agg_trades(symbol: str, start_ms: int, end_ms: int, first_id: int, start_price: float | None = None,
                   rate_per_s: float = 3.0, seed: int | None = None) -> list[dict]:
    """Synthetic aggregated trades with a built-in price-impact relationship: buys push the
    price up, sells push it down (so order-flow analytics find a positive 'Kyle lambda')."""
    rng = np.random.default_rng(seed)
    span = max(0, end_ms - start_ms)
    n = int(rng.poisson(rate_per_s * span / 1000)) if span else 0
    if n == 0:
        return []
    times = np.sort(rng.integers(start_ms, end_ms, size=n))
    adv = _profile(symbol)[3]
    px0 = start_price or simulator.last_price(symbol)
    notional = adv / 400_000 * rng.lognormal(0, 1.3, n)              # heavy-tailed trade sizes
    side = np.where(rng.random(n) < 0.5, 1.0, -1.0)
    # order flow is a little persistent (meta-orders get split into many child trades)
    for i in range(1, n):
        if rng.random() < 0.35:
            side[i] = side[i - 1]
    impact = 2.5e-10 * side * notional                                  # ~2.5 bps per $1M of net aggressive flow
    noise = rng.normal(0, 0.00003, n)
    mid = px0 * np.exp(np.cumsum(impact + noise))
    prices = mid * (1 + side * 0.00003)   # trades print at bid/ask, not mid -> "bid-ask bounce"
    qty = notional / prices
    return [{"a": first_id + i, "p": f"{prices[i]:.8g}", "q": f"{qty[i]:.6g}", "T": int(times[i]),
             "m": bool(side[i] < 0)} for i in range(n)]
