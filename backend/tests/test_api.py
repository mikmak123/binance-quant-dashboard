import asyncio

from fastapi.testclient import TestClient

from app import ingest, ticks
from app.main import app


def test_end_to_end_offline():
    with TestClient(app) as c:
        assert c.get("/api/health").json()["database"] is True
        assert c.get("/api/system/status").json()["mode"] == "sim"

        ov = c.get("/api/market/overview").json()
        assert ov["pairs"] > 5 and ov["top"][0]["quote_volume"] >= ov["top"][-1]["quote_volume"]

        k = c.get("/api/market/klines", params={"symbol": "ETHUSDT", "interval": "1h", "limit": 300}).json()
        assert len(k["time"]) == 300 and len(k["rsi14"]) == 300

        ob = c.get("/api/market/orderbook", params={"symbol": "BTCUSDT"}).json()
        assert ob["best_ask"] > ob["best_bid"]

        assert c.get("/api/market/funding", params={"symbol": "BTCUSDT"}).json()["available"]

        # pipeline -> warehouse
        res = asyncio.run(ingest.run_once())
        assert res["status"] == "success" and res["rows_upserted"] > 0
        again = asyncio.run(ingest.run_once())  # idempotent incremental run
        assert again["status"] == "success"
        cov = c.get("/api/quality/coverage").json()["coverage"]
        assert {(r["symbol"], r["interval"]) for r in cov} >= {("BTCUSDT", "1d"), ("ETHUSDT", "1h")}
        assert all(r["rows"] == r["expected_rows"] for r in cov)  # no duplicates, no gaps

        rep = c.get("/api/quality/report", params={"symbol": "BTCUSDT", "interval": "1d"}).json()
        assert rep["rows"] > 300
        t0 = rep["series"]["time"][-20]
        assert c.post("/api/quality/flags", json={"symbol": "BTCUSDT", "interval": "1d",
                                                  "open_time": t0, "flag": "bad"}).json()["ok"]
        rep = c.get("/api/quality/report", params={"symbol": "BTCUSDT", "interval": "1d"}).json()
        assert rep["bad_flags"] == 1

        risk = c.post("/api/risk/portfolio", json={"weights": {"ETHUSDT": 0.6, "SOLUSDT": 0.4},
                                                   "lookback_days": 365}).json()
        assert risk["symbols"] == ["ETHUSDT", "SOLUSDT"]
        assert len(risk["correlation"]) == 2 and risk["data_sources"]["ETHUSDT"]["source"] == "warehouse"
        assert risk["data_sources"]["BTCUSDT"]["excluded_bad_bars"] == 1
        assert len(risk["scenarios"]) == 5 and risk["monte_carlo"]["horizon"] == 30

        bt = c.post("/api/backtest", json={"symbol": "BTCUSDT", "strategy": "rsi_reversion",
                                           "lookback_days": 365}).json()
        assert "sharpe" in bt["metrics"] and len(bt["timeline"]["equity"]) > 300

        assert c.post("/api/backtest", json={"strategy": "nope"}).status_code == 400

        fut = c.get("/api/futures/overview", params={"symbol": "ETHUSDT"}).json()
        assert fut["available"] and fut["mode"] == "sim" and len(fut["prices"]["basis_bps"]) > 100
        assert fut["term_structure"][-1]["annualized"] > 0 and fut["summary"]["regime"] is not None
        carry = c.get("/api/futures/carry").json()
        assert len(carry["rows"]) == 3

        cta = c.post("/api/cta/backtest", json={"symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
                                                "lookback_days": 395}).json()
        assert cta["metrics"]["ann_vol"] > 0 and len(cta["timeline"]["equity"]) > 200

        inst = c.get("/api/instruments").json()
        spot = {r["symbol"]: r for r in inst if r["market"] == "spot"}
        assert spot["BTCUSDT"]["tick_size"] == 0.01 and spot["BTCUSDT"]["min_notional"] == 5
        assert any(r["market"] == "usdm" for r in inst)

        ob = c.get("/api/market/orderbook", params={"symbol": "ETHUSDT"}).json()
        assert ob["spec"]["step_size"] > 0 and ob["impact"][0]["order"]["valid"]

        blot = c.post("/api/blotter/run", json={"symbols": ["BTCUSDT", "ETHUSDT", "SOLUSDT"],
                                                "lookback_days": 395, "lot_method": "LIFO"}).json()
        assert blot["reconciliation"]["reconciles"] and blot["summary"]["fills"] > 0
        assert blot["params"]["lot_method"] == "LIFO" and blot["spec_sources"]["BTCUSDT"] == "simulator"

        asyncio.run(ticks.run_once())
        cov = c.get("/api/ticks/coverage").json()["coverage"]
        assert {r["symbol"] for r in cov} == {"BTCUSDT", "ETHUSDT"} and all(r["trades"] > 1000 for r in cov)
        tk = c.get("/api/ticks/summary", params={"symbol": "BTCUSDT", "minutes": 60, "bucket": "1m"}).json()
        assert tk["enough_data"] and len(tk["bars"]["time"]) >= 50 and tk["signature"]

        runs = c.get("/api/quality/runs").json()
        assert runs[0]["status"] == "success"

        with c.websocket_connect("/ws/market/BTCUSDT") as ws:
            kinds = set()
            for _ in range(12):
                kinds.add(ws.receive_json()["type"])
                if {"book", "trades"} <= kinds:
                    break
            assert {"status", "book", "trades"} <= kinds
