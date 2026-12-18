"""Contract specs, order rounding, lot accounting, the paper blotter and tick analytics."""
import asyncio
import time

import httpx
import polars as pl
import pytest

from app import binance as B
from app import instruments as I
from app import ticks as TK
from app.blotter import Book, run_blotter
from app.simulator import sim_agg_trades, sim_instrument_specs

# Binance's documented exchangeInfo shape (trimmed)
SPOT_ENTRY = {"symbol": "BTCUSDT", "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT", "filters": [
    {"filterType": "PRICE_FILTER", "minPrice": "0.01", "maxPrice": "1000000.00", "tickSize": "0.01"},
    {"filterType": "LOT_SIZE", "minQty": "0.00001", "maxQty": "9000.00000000", "stepSize": "0.00001"},
    {"filterType": "NOTIONAL", "minNotional": "5.00000000", "applyMinToMarket": True}]}
USDM_ENTRY = {"symbol": "BTCUSDT_270326", "pair": "BTCUSDT", "contractType": "CURRENT_QUARTER", "deliveryDate": 1806048000000,
              "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT", "filters": [
                  {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                  {"filterType": "LOT_SIZE", "minQty": "0.001", "maxQty": "1000", "stepSize": "0.001"},
                  {"filterType": "MIN_NOTIONAL", "notional": "100"}]}


def test_parse_binance_filters():
    s = I.parse_spot(SPOT_ENTRY)
    assert (s["tick_size"], s["step_size"], s["min_qty"], s["min_notional"]) == (0.01, 0.00001, 0.00001, 5.0)
    f = I.parse_usdm(USDM_ENTRY)
    assert f["contract_type"] == "CURRENT_QUARTER" and f["min_notional"] == 100 and f["step_size"] == 0.001
    perp = I.parse_usdm({**USDM_ENTRY, "contractType": "PERPETUAL", "deliveryDate": 4133404800000})
    assert perp["delivery_date"] is None  # Binance's year-2100 placeholder for perpetuals


def test_rounding_is_exact_and_conservative():
    assert I.round_qty(0.123456789, 0.00001) == 0.12345            # toward zero
    assert I.round_qty(-0.123456789, 0.00001) == -0.12345
    assert I.round_qty(0.3, 0.1) == 0.3                              # no float drift (0.30000000000000004)
    assert I.round_price(95000.123, 0.01, +1) == 95000.13            # buys round up
    assert I.round_price(95000.129, 0.01, -1) == 95000.12            # sells round down
    spec = I.parse_spot(SPOT_ENTRY)
    assert I.check_order(0.00003, 95000, spec)["reason"] == "below minimum order value"   # $2.85 < $5
    assert I.check_order(0.000001, 95000, spec)["reason"] == "below one lot step"
    ok = I.check_order(0.0123456, 95000, spec)
    assert ok["valid"] and ok["qty"] == 0.01234


def test_lot_accounting_fifo_lifo_and_flip():
    for method, realized in (("FIFO", (110 - 100) * 1 + (110 - 105) * 0.5), ("LIFO", (110 - 105) * 1 + (110 - 100) * 0.5)):
        b = Book(method=method)
        b.fill("X", 1, 100, 1)
        b.fill("X", 1, 105, 2)
        b.fill("X", -1.5, 110, 3)            # partial close of two lots
        assert b.realized["X"] == pytest.approx(realized)
        assert sum(l.qty for l in b.open["X"]) == pytest.approx(0.5)
    b = Book()
    b.fill("X", 1, 100, 1)
    b.fill("X", -3, 90, 2)                   # close the long at a loss and flip to short 2
    assert b.realized["X"] == pytest.approx(-10)
    assert [(l.side, l.qty, l.price) for l in b.open["X"]] == [(-1, 2, 90)]
    assert b.unrealized("X", 80) == pytest.approx(20)  # short profits as price falls


def _closes(n=700):
    from tests.test_analytics import _universe
    return _universe(n, ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT"))


@pytest.mark.parametrize("method", ["FIFO", "LIFO"])
def test_blotter_reconciles_to_nav(method):
    c = _closes()
    specs = {s: sim_instrument_specs(s) for s in c.columns if s != "time"}
    r = run_blotter(c, specs, lot_method=method)
    rec = r["reconciliation"]
    assert rec["reconciles"] and abs(rec["difference"]) < 0.01
    assert r["summary"]["fills"] > 50 and r["summary"]["fees"] > 0
    for f in r["fills"]:                                   # every fill is exchange-valid
        sp = specs[f["symbol"]]
        assert f["qty"] / sp["step_size"] == pytest.approx(round(f["qty"] / sp["step_size"]), abs=1e-6)
        assert f["price"] / sp["tick_size"] == pytest.approx(round(f["price"] / sp["tick_size"]), abs=1e-6)
        assert f["notional"] >= sp["min_notional"]
    # positions equal the sum of open lots
    for p in r["positions"]:
        lots = [l for l in r["open_lots"] if l["symbol"] == p["symbol"]]
        signed = sum(l["qty"] * (1 if l["side"] == "long" else -1) for l in lots)
        assert signed == pytest.approx(p["qty"], abs=1e-9)


def test_blotter_small_account_hits_exchange_minimums():
    c = _closes()
    specs = {s: {**sim_instrument_specs(s), "min_notional": 50.0} for s in c.columns if s != "time"}
    r = run_blotter(c, specs, nav0=5_000, band_pct=0)
    assert r["summary"]["skipped_orders"]["min_notional"] > 0
    assert r["reconciliation"]["reconciles"]


def test_tick_analytics_recovers_price_impact():
    now = int(time.time() * 1000)
    tr = sim_agg_trades("BTCUSDT", now - 3 * 3_600_000, now, 1, 95_000, seed=3)
    df = pl.DataFrame({"time": [t["T"] for t in tr], "price": [float(t["p"]) for t in tr],
                       "qty": [float(t["q"]) for t in tr], "is_buyer_maker": [t["m"] for t in tr]})
    r = TK.tick_analytics(df, "1m")
    lam = r["impact"]["kyle_lambda_bps_per_musd"]
    assert 1.0 < lam < 5.0 and r["impact"]["t_stat"] > 2          # simulator injects ~2.5 bps per $1M
    sig = {x["seconds"]: x["realized_vol_ann"] for x in r["signature"]}
    assert sig[1] > sig[60]                                       # bid-ask bounce inflates 1s vol
    assert sum(r["bars"]["trades"]) == r["trades"]
    assert 0 < r["summary"]["buy_share"] < 1


def test_tick_ingestion_pages_by_id_without_gaps(monkeypatch):
    """Live path: first call finds the start id by time window, then pages forward by id."""
    total = 2350
    first_id = 5_000
    base_t = int(time.time() * 1000) - 30 * 60_000

    def handler(request: httpx.Request) -> httpx.Response:
        p = request.url.params
        if request.url.path == "/api/v3/ping":
            return httpx.Response(200, json={})
        if request.url.path != "/api/v3/aggTrades":
            return httpx.Response(404)
        start = int(p["fromId"]) if "fromId" in p else first_id
        n = min(int(p["limit"]), first_id + total - start)
        return httpx.Response(200, json=[{"a": i, "p": "100.0", "q": "1", "T": base_t + (i - first_id) * 500,
                                          "m": i % 2 == 0} for i in range(start, start + max(n, 0))])

    g = B.BinanceGateway()
    g.mode = "live"
    g._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(TK, "gateway", g)
    stored: list[int] = []
    monkeypatch.setattr(TK, "_last_trade", lambda s: (stored[-1], None, None) if stored else (None, None, None))
    monkeypatch.setattr(TK.db, "insert_agg_trades", lambda s, trades, src: stored.extend(t["a"] for t in trades) or len(trades))
    r = asyncio.run(TK.ingest_symbol("BTCUSDT"))
    assert r["caught_up"] and r["inserted"] == total
    assert stored == list(range(first_id, first_id + total))     # contiguous ids: nothing missed or duplicated
    assert asyncio.run(TK.ingest_symbol("BTCUSDT"))["inserted"] == 0   # incremental: nothing new
