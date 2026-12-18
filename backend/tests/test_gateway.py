"""Live-path tests for the Binance gateway, with Binance replaced by an in-process mock.

Checks geo-block failover (HTTP 451 on the first host), pagination of /klines,
error mapping, and auto-fallback to the simulator when nothing is reachable."""
import asyncio

import httpx
import pytest

from app import binance as B
from app.simulator import MarketSimulator

sim = MarketSimulator()


def make_handler(calls):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.url.host, request.url.path))
        if request.url.host == "data-api.binance.vision":
            return httpx.Response(451, json={"code": 0, "msg": "Service unavailable from a restricted location"})
        p = request.url.params
        if request.url.path == "/api/v3/ping":
            return httpx.Response(200, json={})
        if request.url.path == "/api/v3/klines":
            if p["symbol"] == "NOPEUSDT":
                return httpx.Response(400, json={"code": -1121, "msg": "Invalid symbol."})
            start = int(p["startTime"]) if "startTime" in p else None
            return httpx.Response(200, json=sim.klines(p["symbol"], p["interval"], start, None, int(p["limit"])))
        return httpx.Response(404)
    return handler


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def _restore_mode():
    old = B.settings.data_mode
    yield
    object.__setattr__(B.settings, "data_mode", old)  # settings is frozen; tests poke it directly


def fresh_gateway(handler, monkeypatch, mode="auto"):
    object.__setattr__(B.settings, "data_mode", mode)
    g = B.BinanceGateway()
    g._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return g


def test_failover_skips_geoblocked_host_and_paginates(monkeypatch):
    calls = []
    g = fresh_gateway(make_handler(calls), monkeypatch)
    run(g.probe())
    assert g.mode == "live" and g.active_endpoint == "https://api.binance.com"
    step = 3_600_000
    start = sim.klines("BTCUSDT", "1h", limit=1)[0][0] - 1200 * step
    rows = run(g.klines_range("BTCUSDT", "1h", start))
    assert len(rows) == 1201
    assert len({r[0] for r in rows}) == len(rows)  # no overlap between pages
    kline_calls = [c for c in calls if c[1] == "/api/v3/klines"]
    assert len(kline_calls) == 2 and all(h == "api.binance.com" for h, _ in kline_calls)


def test_bad_symbol_is_a_client_error_not_a_failover(monkeypatch):
    g = fresh_gateway(make_handler([]), monkeypatch)
    run(g.probe())
    with pytest.raises(B.BinanceError) as e:
        run(g.klines("NOPEUSDT", "1h"))
    assert e.value.status == 400 and g.mode == "live"


def test_unreachable_falls_back_to_simulator_in_auto_mode(monkeypatch):
    def dead(_):
        raise httpx.ConnectError("no route")
    g = fresh_gateway(dead, monkeypatch)
    run(g.probe())
    assert g.mode == "sim"
    assert len(run(g.klines("BTCUSDT", "1d", limit=10))) == 10


def test_live_mode_never_simulates(monkeypatch):
    def dead(_):
        raise httpx.ConnectError("no route")
    g = fresh_gateway(dead, monkeypatch, mode="live")
    g.mode = "live"
    with pytest.raises(B.Unreachable):
        run(g.klines("BTCUSDT", "1d", limit=10))
