"""Real-time market stream: Binance WebSocket -> backend hub -> browser WebSockets.

Why proxy through the backend instead of letting the browser hit Binance directly?
* One upstream connection per symbol, fanned out to N browser tabs (fewer connections).
* Server-side analytics (spread, microprice, imbalance, impact) are computed once.
* Browsers on locked-down networks only need to reach *our* host.
* We can transparently fall back: Binance WS -> REST polling -> simulator.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time

from fastapi import WebSocket
from websockets.asyncio.client import connect

from . import analytics as A
from .binance import gateway
from .config import settings
from .simulator import simulator

log = logging.getLogger(__name__)

BOOK_THROTTLE_S = 0.25   # max 4 order-book snapshots/sec to the browser
TRADE_FLUSH_S = 0.25


class SymbolFeed:
    def __init__(self, symbol: str) -> None:
        self.symbol = symbol
        self.clients: set[WebSocket] = set()
        self.task: asyncio.Task | None = None
        self.source = "connecting"
        self._last_book = 0.0
        self._trades: list[dict] = []
        self._last_flush = 0.0

    async def broadcast(self, msg: dict) -> None:
        if not self.clients:
            return
        text = json.dumps(msg, separators=(",", ":"))
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)

    async def _set_source(self, source: str) -> None:
        self.source = source
        await self.broadcast({"type": "status", "source": source, "symbol": self.symbol})

    # ---- normalised handlers shared by every source ----
    async def on_book(self, depth: dict) -> None:
        now = time.monotonic()
        if now - self._last_book < BOOK_THROTTLE_S:
            return
        self._last_book = now
        stats = A.orderbook_analytics(depth, [50_000, 250_000, 1_000_000])
        stats["bids"] = [[float(p), float(q)] for p, q in depth["bids"][:20]]
        stats["asks"] = [[float(p), float(q)] for p, q in depth["asks"][:20]]
        stats.pop("curve", None)
        await self.broadcast({"type": "book", "ts": int(time.time() * 1000), **stats})

    async def on_trade(self, price: float, qty: float, ts: int, buyer_is_maker: bool) -> None:
        # buyer_is_maker == True  => aggressor was a seller
        self._trades.append({"p": price, "q": qty, "t": ts, "side": "sell" if buyer_is_maker else "buy"})
        now = time.monotonic()
        if now - self._last_flush >= TRADE_FLUSH_S:
            self._last_flush = now
            batch, self._trades = self._trades[-100:], []
            await self.broadcast({"type": "trades", "trades": batch})

    async def on_ticker(self, d: dict) -> None:
        await self.broadcast({"type": "ticker", "last": float(d["c"]), "open": float(d["o"]),
                              "high": float(d["h"]), "low": float(d["l"]),
                              "quote_volume": float(d["q"])})

    # ---- sources ----
    async def _binance_ws(self) -> None:
        s = self.symbol.lower()
        path = f"/stream?streams={s}@trade/{s}@depth20@100ms/{s}@miniTicker"
        last_exc: Exception | None = None
        for base in settings.ws_endpoints:
            try:
                async with connect(base + path, open_timeout=6, ping_interval=20, max_size=2**22) as ws:
                    await self._set_source(base)
                    async for raw in ws:
                        msg = json.loads(raw)
                        stream, d = msg.get("stream", ""), msg.get("data", {})
                        if stream.endswith("@trade"):
                            await self.on_trade(float(d["p"]), float(d["q"]), int(d["T"]), bool(d["m"]))
                        elif "@depth" in stream:
                            await self.on_book(d)
                        elif stream.endswith("@miniTicker"):
                            await self.on_ticker(d)
                return  # upstream closed cleanly -> caller reconnects
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                last_exc = exc
                log.info("WS endpoint %s failed: %s", base, exc)
        raise ConnectionError(f"all Binance WS endpoints failed: {last_exc}")

    async def _rest_poll(self, seconds: float) -> None:
        """Fallback when WebSockets are blocked but REST works (common behind corporate proxies)."""
        await self._set_source(f"rest-poll:{gateway.active_endpoint}")
        seen: set[int] = set()
        end = time.monotonic() + seconds
        while time.monotonic() < end and gateway.mode == "live":
            depth = await gateway.depth(self.symbol, 100)
            self._last_book = 0
            await self.on_book(depth)
            for t in await gateway.recent_trades(self.symbol, 50):
                if t["id"] not in seen:
                    seen.add(t["id"])
                    await self.on_trade(float(t["price"]), float(t["qty"]), int(t["time"]), bool(t["isBuyerMaker"]))
            await asyncio.sleep(1.0)

    async def _simulated(self, seconds: float) -> None:
        await self._set_source("simulator")
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._last_book = 0
            await self.on_book(simulator.depth(self.symbol, 50))
            for _ in range(3):
                t = simulator.trade(self.symbol)
                await self.on_trade(float(t["p"]), float(t["q"]), t["T"], t["m"])
            await asyncio.sleep(0.3)

    async def run(self) -> None:
        backoff = 1.0
        while self.clients:
            try:
                if gateway.mode == "sim":
                    await self._simulated(30)
                    continue
                await self._binance_ws()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("live stream for %s unavailable (%s); degrading", self.symbol, exc)
                try:
                    if gateway.mode == "live":
                        await self._rest_poll(60)   # retry WS every minute
                    else:
                        await self._simulated(30)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    await asyncio.sleep(min(backoff, 30))
                    backoff *= 2


class StreamHub:
    def __init__(self) -> None:
        self.feeds: dict[str, SymbolFeed] = {}

    async def subscribe(self, symbol: str, ws: WebSocket) -> SymbolFeed:
        feed = self.feeds.get(symbol)
        if feed is None:
            feed = self.feeds[symbol] = SymbolFeed(symbol)
        feed.clients.add(ws)
        if feed.task is None or feed.task.done():
            feed.task = asyncio.create_task(feed.run())
        await ws.send_text(json.dumps({"type": "status", "source": feed.source, "symbol": symbol}))
        return feed

    async def unsubscribe(self, feed: SymbolFeed, ws: WebSocket) -> None:
        feed.clients.discard(ws)
        if not feed.clients and feed.task:
            feed.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await feed.task
            self.feeds.pop(feed.symbol, None)

    async def shutdown(self) -> None:
        for feed in list(self.feeds.values()):
            if feed.task:
                feed.task.cancel()


hub = StreamHub()
