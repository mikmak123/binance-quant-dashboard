"""Futures source chain with Binance mocked: live fapi, geo-blocked -> public archive, unavailable."""
import asyncio
import csv
import io
import zipfile
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app import binance as B
from app import futures as F

DAY = 86_400_000


def _zip(rows, header=None):
    buf = io.StringIO()
    w = csv.writer(buf)
    if header:
        w.writerow(header)
    w.writerows(rows)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zf:
        zf.writestr("data.csv", buf.getvalue())
    return out.getvalue()


def archive_handler(request: httpx.Request) -> httpx.Response:
    host, path = request.url.host, request.url.path
    if host == "fapi.binance.com":
        return httpx.Response(451, json={"msg": "restricted location"})
    if host != "data.binance.vision":
        return httpx.Response(404)
    name = path.rsplit("/", 1)[-1]
    if request.method == "HEAD":
        return httpx.Response(200)
    if "/metrics/" in path:
        day = datetime.strptime(name[-14:-4], "%Y-%m-%d")
        rows = []
        for i in range(288):
            ts = day + timedelta(minutes=5 * i)
            rows.append([ts.strftime("%Y-%m-%d %H:%M:%S"), "BTCUSDT", 80000 + i, (80000 + i) * 1e5, 1.9, 1.7, 2.1, 0.98])
        return httpx.Response(200, content=_zip(rows, ["create_time", "symbol", "sum_open_interest", "sum_open_interest_value",
                                                        "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
                                                        "count_long_short_ratio", "sum_taker_long_short_vol_ratio"]))
    if "/fundingRate/" in path:
        y, m = map(int, name[-11:-4].split("-"))
        if (y, m) == (datetime.now(timezone.utc).year, datetime.now(timezone.utc).month):
            return httpx.Response(404)  # current month isn't published yet
        start = int(datetime(y, m, 1, tzinfo=timezone.utc).timestamp() * 1000)
        rows = [[start + i * 8 * 3_600_000, 8, 0.0001] for i in range(90)]
        return httpx.Response(200, content=_zip(rows, ["calc_time", "funding_interval_hours", "last_funding_rate"]))
    if "/klines/" in path:
        if "/monthly/" in path:
            y, m = map(int, name[-11:-4].split("-"))
            start = datetime(y, m, 1, tzinfo=timezone.utc)
            days = [start + timedelta(days=i) for i in range(31) if (start + timedelta(days=i)).month == m]
        else:
            days = [datetime.strptime(name[-14:-4], "%Y-%m-%d").replace(tzinfo=timezone.utc)]
        rows = [[int(d.timestamp() * 1000), 1, 1, 1, 100_050, 1, 0, 5e9, 1, 0, 0, 0] for d in days]
        return httpx.Response(200, content=_zip(rows))  # old-style files have no header
    return httpx.Response(404)


def live_handler(request: httpx.Request) -> httpx.Response:
    path, p = request.url.path, request.url.params
    now = int(datetime.now(timezone.utc).timestamp() * 1000) // DAY * DAY
    if path == "/fapi/v1/ping":
        return httpx.Response(200, json={})
    if path == "/fapi/v1/klines":
        n = int(p["limit"])
        return httpx.Response(200, json=[[now - (n - 1 - i) * DAY, "1", "1", "1", "100050", "1", 0, "5e9", 1, "0", "0", "0"] for i in range(n)])
    if path == "/fapi/v1/fundingRate":
        return httpx.Response(200, json=[{"symbol": p["symbol"], "fundingTime": now - i * 28_800_000, "fundingRate": "0.0002"} for i in range(60)][::-1])
    if path.startswith("/futures/data/"):
        n = int(p["limit"])
        recs = []
        for i in range(n):
            t = now - (n - 1 - i) * 14_400_000
            recs.append({"timestamp": t, "sumOpenInterest": str(1000 + i), "sumOpenInterestValue": str((1000 + i) * 1e5),
                         "longShortRatio": "1.5", "buySellRatio": "1.1"})
        return httpx.Response(200, json=recs)
    if path == "/fapi/v1/premiumIndex":
        both = [{"symbol": "BTCUSDT", "markPrice": "100050", "indexPrice": "100000", "lastFundingRate": "0.0001",
                 "nextFundingTime": now + DAY, "time": now},
                {"symbol": "BTCUSDT_270326", "markPrice": "102000", "indexPrice": "100000", "lastFundingRate": "0",
                 "nextFundingTime": 0, "time": now}]
        return httpx.Response(200, json=both[0] if "symbol" in p else both)
    if path == "/fapi/v1/openInterest":
        return httpx.Response(200, json={"openInterest": "1000", "time": now})
    if path == "/fapi/v1/exchangeInfo":
        return httpx.Response(200, json={"symbols": [
            {"symbol": "BTCUSDT", "pair": "BTCUSDT", "contractType": "PERPETUAL", "status": "TRADING", "deliveryDate": 4133404800000},
            {"symbol": "BTCUSDT_270326", "pair": "BTCUSDT", "contractType": "CURRENT_QUARTER", "status": "TRADING",
             "deliveryDate": now + 100 * DAY}]})
    return httpx.Response(404)


def _setup(monkeypatch, handler):
    g = B.BinanceGateway()
    g.mode = "live"
    g._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(F, "gateway", g)
    return F.FuturesData()


def test_archive_fallback_when_live_futures_geoblocked(monkeypatch):
    fd = _setup(monkeypatch, archive_handler)

    async def go():
        await fd.probe(force=True)
        assert fd.mode == "archive" and "451" in fd.reason
        perp = await fd.perp_daily("BTCUSDT", 60)
        fund = await fd.funding("BTCUSDT", 60)
        pos = await fd.positioning("BTCUSDT", 10)
        return perp, fund, pos

    perp, fund, pos = asyncio.run(go())
    assert 55 <= len(perp) <= 61 and perp["close"][-1] == 100_050
    assert perp["time"].is_sorted() and perp["time"].n_unique() == perp.height
    assert len(fund) > 0 and fund["rate"][-1] == pytest.approx(0.0001)
    assert len(pos) == 10 * 6                       # 4h samples from 5-minute rows
    assert pos["ls_ratio"][0] == pytest.approx(2.1) and pos["top_ls_ratio"][0] == pytest.approx(1.7)


def test_live_source_and_term_structure(monkeypatch):
    fd = _setup(monkeypatch, live_handler)

    async def go():
        await fd.probe(force=True)
        return (await fd.perp_daily("BTCUSDT", 30), await fd.positioning("BTCUSDT", 30),
                await fd.live_snapshot("BTCUSDT"), await fd.term_structure("BTCUSDT"),
                await fd.carry_snapshot(["BTCUSDT"]))

    perp, pos, snap, term, carry = asyncio.run(go())
    assert fd.mode == "live" and len(perp) == 30
    assert list(pos.columns) == ["time", "oi", "oi_value", "ls_ratio", "top_ls_ratio", "taker_ratio"]
    assert snap["premium_bps"] == pytest.approx(5.0)
    q = [t for t in term if t["type"] == "CURRENT_QUARTER"][0]
    assert q["basis_pct"] == pytest.approx(0.02) and q["annualized"] == pytest.approx(0.02 * 365 / 100, rel=0.02)
    assert carry[0]["funding_7d_ann"] == pytest.approx(0.0002 * 3 * 365)


def test_unavailable_when_nothing_reachable(monkeypatch):
    fd = _setup(monkeypatch, lambda r: httpx.Response(451))
    asyncio.run(fd.probe(force=True))
    assert fd.mode == "unavailable"


def test_oi_regimes():
    assert F.oi_regime(0.05, 0.1)["label"] == "New longs"
    assert F.oi_regime(0.05, -0.1)["label"] == "Short covering"
    assert F.oi_regime(-0.05, 0.1)["label"] == "New shorts"
    assert F.oi_regime(-0.05, -0.1)["label"] == "Long liquidation"
