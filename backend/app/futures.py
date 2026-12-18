"""Binance USD-M perpetual futures data: prices, basis, funding, open interest, positioning.

Source selection (re-checked every 10 minutes):
  1. live     - fapi.binance.com REST. Real-time, but returns HTTP 451 to US IP addresses.
  2. archive  - data.binance.vision, Binance's public file archive of zipped CSVs. Same exchange
                data, published with a ~1 day lag (monthly files for funding). Used when the
                live API is geo-blocked.
  3. sim      - only if the spot side is already simulated (fully offline demo).
  4. unavailable - live spot data but no futures source: we say so rather than fake it.

Every function returns a tidy Polars frame with an Int64 millisecond `time` column, so the rest of
the code doesn't care which source produced them.
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import math
import random
import time
import zipfile
import zlib
from datetime import date, datetime, timedelta, timezone

import httpx
import numpy as np
import polars as pl

from .binance import gateway
from .config import settings
from .simulator import _profile, simulator

log = logging.getLogger(__name__)
DAY_MS = 86_400_000
FUNDINGS_PER_YEAR = 3 * 365  # Binance perps fund every 8h


def _ms(v) -> int:
    t = int(float(v))
    return t // 1000 if t > 10**14 else t  # some archive files use microseconds


def _frame(rows: list[tuple], schema: dict) -> pl.DataFrame:
    """Rows -> typed frame, de-duplicated on time (last wins) and sorted."""
    return pl.DataFrame(rows, schema=schema, orient="row").unique("time", keep="last").sort("time")


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _last_friday(year: int, month: int) -> date:
    d = date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)
    while d.weekday() != 4:
        d -= timedelta(days=1)
    return d


class FuturesData:
    REPROBE_SECONDS = 600

    def __init__(self) -> None:
        self.mode: str | None = None
        self.reason: str | None = None
        self.checked_at: float = 0.0
        self._files: dict[str, tuple[float, list[list[str]] | None]] = {}
        self._ttl: dict = {}
        self._sem: asyncio.Semaphore | None = None

    # ------------------------------------------------------------------ plumbing
    @property
    def sem(self) -> asyncio.Semaphore:
        if self._sem is None:
            self._sem = asyncio.Semaphore(8)
        return self._sem

    def status(self) -> dict:
        return {"mode": self.mode, "reason": self.reason,
                "source": {"live": settings.futures_endpoint, "archive": settings.archive_base,
                           "sim": "simulator"}.get(self.mode or "", None)}

    async def probe(self, force: bool = False) -> None:
        if not force and self.mode and time.time() - self.checked_at < self.REPROBE_SECONDS:
            return
        self.checked_at = time.time()
        if gateway.mode == "sim":
            self.mode, self.reason = "sim", "spot data is simulated, so futures are too"
            return
        reasons = []
        try:
            r = await gateway.client.get(f"{settings.futures_endpoint}/fapi/v1/ping")
            if r.status_code == 200:
                self.mode, self.reason = "live", None
                return
            reasons.append(f"live futures API: HTTP {r.status_code}"
                           + (" (geo-blocked for this region)" if r.status_code == 451 else ""))
        except httpx.HTTPError as exc:
            reasons.append(f"live futures API: {type(exc).__name__}")
        for back in (1, 2, 3):
            d = _today() - timedelta(days=back)
            url = f"{settings.archive_base}/data/futures/um/daily/metrics/BTCUSDT/BTCUSDT-metrics-{d:%Y-%m-%d}.zip"
            try:
                r = await gateway.client.head(url)
                if r.status_code == 200:
                    self.mode = "archive"
                    self.reason = "; ".join(reasons) + " -> using Binance's public data archive (about 1 day behind)"
                    return
                if r.status_code in (403, 451):
                    reasons.append(f"archive: HTTP {r.status_code}")
                    break
            except httpx.HTTPError as exc:
                reasons.append(f"archive: {type(exc).__name__}")
                break
        self.mode, self.reason = "unavailable", "; ".join(reasons) or "no futures source reachable"

    async def _fapi(self, path: str, params: dict | None = None, ttl: float = 30):
        key = (path, tuple(sorted((params or {}).items())))
        hit = self._ttl.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        r = await gateway.client.get(f"{settings.futures_endpoint}{path}", params=params)
        if r.status_code in (403, 451):
            self.checked_at = 0  # force a re-probe next time
            raise RuntimeError(f"futures API blocked (HTTP {r.status_code})")
        r.raise_for_status()
        data = r.json()
        if len(self._ttl) > 500:
            self._ttl.clear()
        self._ttl[key] = (time.monotonic() + ttl, data)
        return data

    async def _csv(self, path: str) -> list[list[str]] | None:
        """Download + unzip + parse one archive file. Immutable files are cached for the
        process lifetime; misses (not yet published) are re-checked after an hour."""
        hit = self._files.get(path)
        if hit and (hit[1] is not None or hit[0] > time.monotonic()):
            return hit[1]
        async with self.sem:
            try:
                r = await gateway.client.get(f"{settings.archive_base}{path}")
            except httpx.HTTPError:
                return None
        rows = None
        if r.status_code == 200:
            with zipfile.ZipFile(io.BytesIO(r.content)) as zf:
                with zf.open(zf.namelist()[0]) as fh:
                    rows = list(csv.reader(io.TextIOWrapper(fh, "utf-8")))
        if len(self._files) > 5000:
            self._files.clear()
        self._files[path] = (time.monotonic() + 3600, rows)
        return rows

    @staticmethod
    def _split_header(rows: list[list[str]]) -> tuple[list[str] | None, list[list[str]]]:
        if rows and rows[0] and not rows[0][0].replace(".", "").replace("-", "").strip().isdigit():
            return [c.strip() for c in rows[0]], rows[1:]
        return None, rows

    # ------------------------------------------------------------------ perp daily klines
    async def perp_daily(self, symbol: str, days: int) -> pl.DataFrame:
        if self.mode == "live":
            data = await self._fapi("/fapi/v1/klines", {"symbol": symbol, "interval": "1d", "limit": min(days, 1500)}, ttl=60)
            rows = [(int(k[0]), float(k[4]), float(k[7])) for k in data]
        elif self.mode == "archive":
            rows = await self._archive_klines(symbol, days)
        else:
            rows = self._sim_perp(symbol, days)
        return _frame(rows, {"time": pl.Int64, "close": pl.Float64, "quote_volume": pl.Float64})

    async def _archive_klines(self, symbol: str, days: int) -> list[tuple]:
        start = _today() - timedelta(days=days)
        paths: list[str] = []
        d = date(start.year, start.month, 1)
        cur = date(_today().year, _today().month, 1)
        months = []
        while d <= cur:
            months.append(d)
            d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
        base = f"/data/futures/um/{{}}/klines/{symbol}/1d/{symbol}-1d-{{}}.zip"
        monthly = await asyncio.gather(*(self._csv(base.format("monthly", f"{m:%Y-%m}")) for m in months[:-1]))
        out_rows: list[list[str]] = []
        for m, rows in zip(months[:-1], monthly):
            if rows is not None:
                out_rows += self._split_header(rows)[1]
            else:  # monthly file not published yet -> fall back to that month's daily files
                paths += [base.format("daily", f"{m + timedelta(days=i):%Y-%m-%d}")
                          for i in range(31) if (m + timedelta(days=i)).month == m.month and m + timedelta(days=i) < _today()]
        paths += [base.format("daily", f"{cur + timedelta(days=i):%Y-%m-%d}") for i in range((_today() - cur).days)]
        for rows in await asyncio.gather(*(self._csv(p) for p in paths)):
            if rows:
                out_rows += self._split_header(rows)[1]
        cutoff = int(datetime.combine(start, datetime.min.time(), timezone.utc).timestamp() * 1000)
        res = [(_ms(r[0]), float(r[4]), float(r[7])) for r in out_rows if len(r) > 7]
        return [x for x in res if x[0] >= cutoff]

    # ------------------------------------------------------------------ funding
    async def funding(self, symbol: str, days: int) -> pl.DataFrame:
        start_ms = int(time.time() * 1000) - days * DAY_MS
        if self.mode == "live":
            data = await self._fapi("/fapi/v1/fundingRate", {"symbol": symbol, "startTime": start_ms, "limit": 1000}, ttl=300)
            rows = [(int(d["fundingTime"]), float(d["fundingRate"])) for d in data]
        elif self.mode == "archive":
            rows = []
            months, d = [], date.fromtimestamp(start_ms / 1000)
            d = date(d.year, d.month, 1)
            while d <= _today():
                months.append(d)
                d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
            files = await asyncio.gather(*(self._csv(
                f"/data/futures/um/monthly/fundingRate/{symbol}/{symbol}-fundingRate-{m:%Y-%m}.zip") for m in months))
            for f in files:
                if not f:
                    continue
                header, body = self._split_header(f)
                ti = header.index("calc_time") if header and "calc_time" in header else 0
                ri = header.index("last_funding_rate") if header and "last_funding_rate" in header else len(body[0]) - 1
                rows += [(_ms(r[ti]), float(r[ri])) for r in body if r]
        else:
            rows = [(int(x["fundingTime"]), float(x["fundingRate"])) for x in simulator.funding(symbol, days * 3)]
        return _frame(rows, {"time": pl.Int64, "rate": pl.Float64}).filter(pl.col("time") >= start_ms)

    # ------------------------------------------------------------------ open interest & positioning
    async def positioning(self, symbol: str, days: int) -> pl.DataFrame:
        """Open interest, long/short account ratio (all traders), top-trader position ratio and
        taker buy/sell volume ratio at 4h resolution. Binance keeps ~30 days of this via the API."""
        days = min(days, 30)
        cols = ["time", "oi", "oi_value", "ls_ratio", "top_ls_ratio", "taker_ratio"]
        if self.mode == "live":
            p = {"symbol": symbol, "period": "4h", "limit": min(days * 6, 500)}
            oi, ls, top, taker = await asyncio.gather(
                self._fapi("/futures/data/openInterestHist", p, ttl=300),
                self._fapi("/futures/data/globalLongShortAccountRatio", p, ttl=300),
                self._fapi("/futures/data/topLongShortPositionRatio", p, ttl=300),
                self._fapi("/futures/data/takerlongshortRatio", p, ttl=300))
            df = pl.DataFrame({"time": [int(x["timestamp"]) for x in oi],
                               "oi": [float(x["sumOpenInterest"]) for x in oi],
                               "oi_value": [float(x["sumOpenInterestValue"]) for x in oi]},
                              schema={"time": pl.Int64, "oi": pl.Float64, "oi_value": pl.Float64})
            for name, src, key in (("ls_ratio", ls, "longShortRatio"), ("top_ls_ratio", top, "longShortRatio"),
                                   ("taker_ratio", taker, "buySellRatio")):
                df = df.join(pl.DataFrame({"time": [int(x["timestamp"]) for x in src],
                                           name: [float(x[key]) for x in src]},
                                          schema={"time": pl.Int64, name: pl.Float64}), on="time", how="left")
            return df.select(cols).unique("time", keep="last").sort("time")
        if self.mode == "archive":
            dates = [_today() - timedelta(days=i) for i in range(days, 0, -1)]
            files = await asyncio.gather(*(self._csv(
                f"/data/futures/um/daily/metrics/{symbol}/{symbol}-metrics-{d:%Y-%m-%d}.zip") for d in dates))
            recs = []
            for f in files:
                if not f:
                    continue
                header, body = self._split_header(f)
                h = header or ["create_time", "symbol", "sum_open_interest", "sum_open_interest_value",
                               "count_toptrader_long_short_ratio", "sum_toptrader_long_short_ratio",
                               "count_long_short_ratio", "sum_taker_long_short_vol_ratio"]
                recs += [dict(zip(h, r)) for r in body if r]
            if not recs:
                return pl.DataFrame(schema={c: (pl.Int64 if c == "time" else pl.Float64) for c in cols})
            ts = pl.col("create_time").str.to_datetime("%Y-%m-%d %H:%M:%S", time_zone="UTC")
            num = lambda c: pl.col(c).replace("", None).cast(pl.Float64, strict=False)  # noqa: E731
            return (pl.DataFrame(recs, infer_schema_length=None)
                      .filter((ts.dt.minute() == 0) & (ts.dt.hour() % 4 == 0))      # 5-minute rows -> 4h samples
                      .select(time=ts.dt.epoch("ms"), oi=num("sum_open_interest"),
                              oi_value=num("sum_open_interest_value"), ls_ratio=num("count_long_short_ratio"),
                              top_ls_ratio=num("sum_toptrader_long_short_ratio"),
                              taker_ratio=num("sum_taker_long_short_vol_ratio"))
                      .unique("time", keep="last").sort("time"))
        return self._sim_positioning(symbol, days)

    # ------------------------------------------------------------------ live-only snapshots
    async def live_snapshot(self, symbol: str) -> dict | None:
        if self.mode != "live":
            return None
        pi, oi = await asyncio.gather(self._fapi("/fapi/v1/premiumIndex", {"symbol": symbol}, ttl=5),
                                      self._fapi("/fapi/v1/openInterest", {"symbol": symbol}, ttl=10))
        mark, index = float(pi["markPrice"]), float(pi["indexPrice"])
        return {"mark": mark, "index": index, "premium_bps": (mark / index - 1) * 1e4 if index else None,
                "funding_rate": float(pi["lastFundingRate"]), "next_funding_time": int(pi["nextFundingTime"]),
                "open_interest": float(oi["openInterest"]), "open_interest_value": float(oi["openInterest"]) * mark,
                "time": int(pi["time"])}

    async def term_structure(self, symbol: str) -> list[dict] | None:
        """Spot -> perp -> current quarter -> next quarter, with annualised basis (the carry a
        cash-and-carry trade locks in). Dated contracts exist for the majors (e.g. BTC, ETH)."""
        if self.mode == "sim":
            spot = simulator.last_price(symbol)
            today = _today()
            out = [{"contract": f"{symbol} (spot index)", "type": "SPOT", "days": 0, "price": spot,
                    "basis_pct": 0.0, "annualized": None}]
            out.append({"contract": f"{symbol} (perpetual)", "type": "PERPETUAL", "days": 0,
                        "price": spot * 1.0003, "basis_pct": 0.0003, "annualized": None})
            for i, (label, carry) in enumerate((("CURRENT_QUARTER", 0.08), ("NEXT_QUARTER", 0.075))):
                q_month = ((today.month - 1) // 3 + 1 + i) * 3           # 3, 6, 9, 12 (may exceed 12)
                q_end = _last_friday(today.year + (q_month - 1) // 12, (q_month - 1) % 12 + 1)
                if q_end <= today:                                      # already expired this quarter
                    continue
                d = (q_end - today).days
                px = spot * (1 + carry * d / 365)
                out.append({"contract": f"{symbol}_{q_end:%y%m%d}", "type": label, "days": d, "price": px,
                            "expiry": q_end.isoformat(), "basis_pct": px / spot - 1, "annualized": carry})
            return out
        if self.mode != "live":
            return None
        info, prem = await asyncio.gather(self._fapi("/fapi/v1/exchangeInfo", None, ttl=3600),
                                          self._fapi("/fapi/v1/premiumIndex", None, ttl=10))
        marks = {p["symbol"]: p for p in prem}
        if symbol not in marks:
            return None
        spot = float(marks[symbol]["indexPrice"])
        now = time.time() * 1000
        out = [{"contract": f"{symbol} (spot index)", "type": "SPOT", "days": 0, "price": spot, "basis_pct": 0.0, "annualized": None},
               {"contract": f"{symbol} (perpetual)", "type": "PERPETUAL", "days": 0,
                "price": float(marks[symbol]["markPrice"]), "basis_pct": float(marks[symbol]["markPrice"]) / spot - 1,
                "annualized": None}]
        for s in info.get("symbols", []):
            if s.get("pair") == symbol and s.get("contractType") in ("CURRENT_QUARTER", "NEXT_QUARTER") \
                    and s.get("status") == "TRADING" and s["symbol"] in marks:
                px = float(marks[s["symbol"]]["markPrice"])
                days = max((int(s["deliveryDate"]) - now) / DAY_MS, 0.5)
                basis = px / spot - 1
                out.append({"contract": s["symbol"], "type": s["contractType"], "days": round(days, 1), "price": px,
                            "expiry": datetime.fromtimestamp(int(s["deliveryDate"]) / 1000, timezone.utc).date().isoformat(),
                            "basis_pct": basis, "annualized": basis * 365 / days})
        return sorted(out, key=lambda x: x["days"])

    async def carry_snapshot(self, symbols: list[str]) -> list[dict]:
        """Per-market funding (carry), basis and open-interest change across the universe."""
        async def one(sym: str) -> dict | None:
            try:
                f, pos, perp = await asyncio.gather(self.funding(sym, 35), self.positioning(sym, 8),
                                                    self.perp_daily(sym, 3))
            except Exception as exc:  # e.g. symbol without a perp
                log.info("carry: %s skipped (%s)", sym, exc)
                return None
            if f.is_empty():
                return None
            r = f["rate"].to_numpy()
            v = pos["oi_value"].drop_nulls().drop_nans().to_numpy()
            oi_chg = None
            if len(v) > 7:
                back = min(len(v) - 1, 42)  # 42 x 4h = 7 days
                oi_chg = float(v[-1] / v[-1 - back] - 1) if v[-1 - back] else None
            return {
                "symbol": sym,
                "funding_last": float(r[-1]),
                "funding_last_ann": float(r[-1] * FUNDINGS_PER_YEAR),
                "funding_7d_ann": float(r[-21:].mean() * FUNDINGS_PER_YEAR),
                "funding_30d_ann": float(r[-90:].mean() * FUNDINGS_PER_YEAR),
                "funding_as_of": int(f["time"][-1]),
                "oi_value": float(v[-1]) if len(v) else None,
                "oi_change_7d": oi_chg,
                "perp_close": float(perp["close"][-1]) if perp.height else None,
                "perp_time": int(perp["time"][-1]) if perp.height else None,
            }
        rows = await asyncio.gather(*(one(s) for s in symbols))
        return [r for r in rows if r]

    # ------------------------------------------------------------------ simulator
    def _sim_perp(self, symbol: str, days: int) -> list[tuple]:
        bars = simulator.klines(symbol, "1d", limit=days)
        rng = random.Random(zlib.crc32(f"BASIS|{symbol}".encode()))
        b, out = 0.0003, []
        for k in bars:
            b = 0.85 * b + 0.15 * 0.0003 + rng.gauss(0, 0.0004)
            out.append((int(k[0]), float(k[4]) * (1 + b), float(k[7]) * 2.5))
        return out

    def _sim_positioning(self, symbol: str, days: int) -> pl.DataFrame:
        bars = simulator.klines(symbol, "4h", limit=days * 6)
        rng = np.random.default_rng(zlib.crc32(f"OI|{symbol}".encode()))
        adv = _profile(symbol)[3]
        oi_val = adv * 4 * np.exp(np.cumsum(rng.normal(0, 0.01, len(bars))))
        px = np.array([float(k[4]) for k in bars])
        ls = 1.6 + np.cumsum(rng.normal(0, 0.03, len(bars))) * 0.3
        return pl.DataFrame({
            "time": [int(k[0]) for k in bars], "oi": oi_val / px, "oi_value": oi_val,
            "ls_ratio": np.clip(ls, 0.6, 3.5), "top_ls_ratio": np.clip(ls * 0.8 + rng.normal(0, 0.05, len(bars)), 0.5, 3.5),
            "taker_ratio": np.clip(1 + rng.normal(0, 0.12, len(bars)), 0.5, 1.8)})


futures = FuturesData()


def oi_regime(price_chg: float | None, oi_chg: float | None) -> dict | None:
    """Classic futures read of price vs open-interest changes."""
    if price_chg is None or oi_chg is None or math.isnan(price_chg) or math.isnan(oi_chg):
        return None
    if price_chg >= 0 and oi_chg >= 0:
        return {"label": "New longs", "detail": "price up with rising open interest: fresh money supporting the move (trend confirmation)"}
    if price_chg >= 0:
        return {"label": "Short covering", "detail": "price up while open interest falls: shorts closing, the rally may lack new buyers"}
    if oi_chg >= 0:
        return {"label": "New shorts", "detail": "price down with rising open interest: fresh selling pressure building"}
    return {"label": "Long liquidation", "detail": "price down while open interest falls: longs exiting / being liquidated"}
