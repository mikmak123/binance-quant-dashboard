"""Async gateway to Binance public market data.

Design points worth calling out:
* Endpoint failover - Binance geo-blocks api.binance.com for US IPs (HTTP 451). We try the
  market-data-only host first, then the global host, then Binance.US, and remember which
  one worked so later calls go straight there.
* Graceful degradation - in DATA_MODE=auto, if *no* endpoint is reachable we switch to the
  simulator so the app is still usable, and surface that loudly in /api/system/status.
  A background re-probe flips back to live as soon as connectivity returns.
* Small TTL cache - the UI polls; we don't want to burn Binance's request-weight budget.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import httpx

from .config import settings
from .simulator import INTERVAL_MS, sim_agg_trades, sim_instrument_specs, simulator

log = logging.getLogger(__name__)


class BinanceError(Exception):
    """Binance rejected the request itself (e.g. bad symbol) - not a connectivity problem."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Unreachable(Exception):
    """No configured endpoint could be reached."""


class _TTLCache:
    def __init__(self) -> None:
        self._data: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> Any | None:
        item = self._data.get(key)
        if item and item[0] > time.monotonic():
            return item[1]
        return None

    def set(self, key: Any, value: Any, ttl: float) -> None:
        if len(self._data) > 2_000:  # crude bound on memory
            self._data.clear()
        self._data[key] = (time.monotonic() + ttl, value)


class BinanceGateway:
    def __init__(self) -> None:
        self._client: httpx.AsyncClient | None = None
        self._active = 0
        self.mode = "sim" if settings.data_mode == "sim" else "live"
        self.last_error: str | None = None
        self.last_probe: float | None = None
        self.futures_available: bool | None = None
        self._cache = _TTLCache()

    # ---------- lifecycle ----------
    async def start(self) -> None:
        self._client = httpx.AsyncClient(
            timeout=settings.http_timeout_seconds,
            headers={"User-Agent": "quant-dashboard/1.0"},
        )
        await self.probe()

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()

    @property
    def client(self) -> httpx.AsyncClient:
        if self._client is None:  # lazily create (e.g. in tests)
            self._client = httpx.AsyncClient(timeout=settings.http_timeout_seconds)
        return self._client

    @property
    def active_endpoint(self) -> str:
        return "simulator" if self.mode == "sim" else settings.rest_endpoints[self._active]

    def status(self) -> dict:
        return {
            "mode": self.mode,
            "configured_mode": settings.data_mode,
            "endpoint": self.active_endpoint,
            "last_error": self.last_error,
            "last_probe": self.last_probe,
            "futures_available": self.futures_available,
        }

    async def probe(self) -> None:
        """Find the first reachable REST endpoint; fall back to sim if allowed."""
        self.last_probe = time.time()
        if settings.data_mode == "sim":
            self.mode = "sim"
            return
        for i, base in enumerate(settings.rest_endpoints):
            try:
                r = await self.client.get(f"{base}/api/v3/ping")
                if r.status_code == 200:
                    if self.mode != "live" or self._active != i:
                        log.info("Binance REST endpoint selected: %s", base)
                    self._active, self.mode, self.last_error = i, "live", None
                    return
                self.last_error = f"{base} -> HTTP {r.status_code}"
            except httpx.HTTPError as exc:
                self.last_error = f"{base} -> {type(exc).__name__}"
        if settings.data_mode == "auto":
            if self.mode != "sim":
                log.warning("No Binance endpoint reachable (%s); using simulator", self.last_error)
            self.mode = "sim"

    # ---------- core request with failover ----------
    async def _get(self, path: str, params: dict | None = None) -> Any:
        endpoints = settings.rest_endpoints
        order = [self._active] + [i for i in range(len(endpoints)) if i != self._active]
        errors = []
        for i in order:
            base = endpoints[i]
            try:
                r = await self.client.get(f"{base}{path}", params=params)
            except httpx.HTTPError as exc:
                errors.append(f"{base}: {type(exc).__name__}")
                continue
            if r.status_code in (403, 451) or r.status_code >= 500:
                errors.append(f"{base}: HTTP {r.status_code}")
                continue
            if r.status_code == 429 or r.status_code == 418:
                raise BinanceError(429, "Binance rate limit hit - back off and retry shortly")
            if r.status_code >= 400:
                try:
                    msg = r.json().get("msg", r.text)
                except ValueError:
                    msg = r.text
                raise BinanceError(r.status_code, msg)
            self._active = i
            return r.json()
        self.last_error = "; ".join(errors)
        raise Unreachable(self.last_error)

    async def _call(self, path: str, params: dict | None, sim_fn, ttl: float) -> Any:
        key = (path, tuple(sorted((params or {}).items())), self.mode)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if self.mode == "sim":
            data = sim_fn()
        else:
            try:
                data = await self._get(path, params)
            except Unreachable:
                if settings.data_mode != "auto":
                    raise
                log.warning("Binance unreachable mid-session; switching to simulator")
                self.mode = "sim"
                data = sim_fn()
        self._cache.set(key, data, ttl)
        return data

    # ---------- public market data ----------
    async def ticker_24h(self) -> list[dict]:
        return await self._call("/api/v3/ticker/24hr", None, lambda: simulator.ticker_24h(), ttl=10)

    async def klines(self, symbol: str, interval: str, start_time: int | None = None,
                     end_time: int | None = None, limit: int = 500) -> list[list]:
        if interval not in INTERVAL_MS:
            raise BinanceError(400, f"Unsupported interval {interval}")
        params: dict[str, Any] = {"symbol": symbol, "interval": interval, "limit": min(limit, 1000)}
        if start_time is not None:
            params["startTime"] = start_time
        if end_time is not None:
            params["endTime"] = end_time
        return await self._call(
            "/api/v3/klines", params,
            lambda: simulator.klines(symbol, interval, start_time, end_time, min(limit, 1000)),
            ttl=5,
        )

    async def klines_range(self, symbol: str, interval: str, start_time: int,
                           end_time: int | None = None) -> list[list]:
        """Paginate /klines (1000 bars per call) from start_time to end_time/now."""
        out: list[list] = []
        cursor = start_time
        step = INTERVAL_MS[interval]
        while True:
            batch = await self.klines(symbol, interval, start_time=cursor, end_time=end_time, limit=1000)
            if not batch:
                break
            out.extend(batch)
            if len(batch) < 1000:
                break
            cursor = int(batch[-1][0]) + step
            await asyncio.sleep(0.05)  # be polite with request weight
        return out

    async def depth(self, symbol: str, limit: int = 100) -> dict:
        return await self._call("/api/v3/depth", {"symbol": symbol, "limit": limit},
                                lambda: simulator.depth(symbol, limit), ttl=1)

    async def exchange_info(self, symbols: list[str]) -> list[dict]:
        """Spot trading rules (tick size, lot size, min notional) for the given symbols."""
        def sim():
            return [{"symbol": s, "__sim__": sim_instrument_specs(s, "spot")} for s in symbols]
        data = await self._call("/api/v3/exchangeInfo",
                                {"symbols": json.dumps(sorted(set(symbols)), separators=(",", ":"))}, sim, ttl=3600)
        return data if isinstance(data, list) else data.get("symbols", [])

    async def agg_trades(self, symbol: str, from_id: int | None = None, start_time: int | None = None,
                         end_time: int | None = None, limit: int = 1000) -> list[dict]:
        """Aggregated trades. Either page forward with from_id, or query a <=1h time window."""
        params: dict[str, Any] = {"symbol": symbol, "limit": limit}
        if from_id is not None:
            params["fromId"] = from_id
        else:
            if start_time is not None:
                params["startTime"] = start_time
            if end_time is not None:
                params["endTime"] = end_time
        if self.mode == "sim":
            return []  # the tick pipeline generates simulated ticks itself (needs continuity state)
        return await self._call("/api/v3/aggTrades", params, lambda: [], ttl=0)

    async def recent_trades(self, symbol: str, limit: int = 50) -> list[dict]:
        def sim():
            return [{"id": i, "price": t["p"], "qty": t["q"], "time": t["T"], "isBuyerMaker": t["m"]}
                    for i, t in enumerate(simulator.trade(symbol) for _ in range(limit))]
        return await self._call("/api/v3/trades", {"symbol": symbol, "limit": limit}, sim, ttl=1)

    async def funding_rates(self, symbol: str, limit: int = 200) -> list[dict] | None:
        """USD-M perpetual funding history. None when futures API is blocked for this region."""
        if self.mode == "sim":
            return simulator.funding(symbol, limit)
        key = ("funding", symbol, limit)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        try:
            r = await self.client.get(f"{settings.futures_endpoint}/fapi/v1/fundingRate",
                                      params={"symbol": symbol, "limit": limit})
        except httpx.HTTPError:
            self.futures_available = False
            return None
        if r.status_code in (403, 451):
            self.futures_available = False
            return None
        if r.status_code >= 400:
            raise BinanceError(r.status_code, r.text[:200])
        self.futures_available = True
        data = r.json()
        self._cache.set(key, data, 60)
        return data


gateway = BinanceGateway()
