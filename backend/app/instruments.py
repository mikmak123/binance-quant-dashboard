"""Reference data: exchange trading rules per instrument ("security master").

Binance publishes, per symbol, the constraints every order must satisfy:
  PRICE_FILTER.tickSize          prices must be a multiple of the tick size
  LOT_SIZE.stepSize / minQty     quantities must be a multiple of the lot step, >= minQty
  NOTIONAL / MIN_NOTIONAL        price x qty must be at least the minimum order value
USD-M futures add a contract type (PERPETUAL / quarterly) and delivery date; each USD-M contract
is one unit of the base asset, so the multiplier is 1 (CME contracts, by contrast, have multipliers
such as $50 x index for the E-mini S&P).

The pipeline refreshes these into the `instruments` table; the paper blotter and live screens
use them to round orders to tradable sizes.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from decimal import ROUND_CEILING, ROUND_DOWN, ROUND_FLOOR, Decimal

import polars as pl
from sqlalchemy import select

from . import db
from .binance import gateway
from .futures import futures
from .simulator import sim_instrument_specs

log = logging.getLogger(__name__)


# ------------------------------------------------------------------ parsing
def _filters(entry: dict) -> dict[str, dict]:
    return {f["filterType"]: f for f in entry.get("filters", [])}


def parse_spot(entry: dict) -> dict:
    if "__sim__" in entry:
        return entry["__sim__"]
    f = _filters(entry)
    notional = f.get("NOTIONAL") or f.get("MIN_NOTIONAL") or {}
    return {
        "symbol": entry["symbol"], "market": "spot", "base_asset": entry.get("baseAsset"),
        "quote_asset": entry.get("quoteAsset"), "status": entry.get("status"),
        "tick_size": float(f.get("PRICE_FILTER", {}).get("tickSize", 0) or 0),
        "step_size": float(f.get("LOT_SIZE", {}).get("stepSize", 0) or 0),
        "min_qty": float(f.get("LOT_SIZE", {}).get("minQty", 0) or 0),
        "max_qty": float(f.get("LOT_SIZE", {}).get("maxQty", 0) or 0) or None,
        "min_notional": float(notional.get("minNotional", 0) or 0),
        "contract_multiplier": 1.0, "contract_type": "SPOT", "delivery_date": None,
        "source": gateway.active_endpoint,
    }


def parse_usdm(entry: dict) -> dict:
    f = _filters(entry)
    delivery = int(entry.get("deliveryDate") or 0)
    return {
        "symbol": entry["symbol"], "market": "usdm", "base_asset": entry.get("baseAsset"),
        "quote_asset": entry.get("quoteAsset"), "status": entry.get("status"),
        "tick_size": float(f.get("PRICE_FILTER", {}).get("tickSize", 0) or 0),
        "step_size": float(f.get("LOT_SIZE", {}).get("stepSize", 0) or 0),
        "min_qty": float(f.get("LOT_SIZE", {}).get("minQty", 0) or 0),
        "max_qty": float(f.get("LOT_SIZE", {}).get("maxQty", 0) or 0) or None,
        "min_notional": float(f.get("MIN_NOTIONAL", {}).get("notional", 0) or 0),
        "contract_multiplier": 1.0,
        "contract_type": entry.get("contractType") or "PERPETUAL",
        # perpetuals carry a far-future placeholder delivery date (year 2100)
        "delivery_date": delivery if 0 < delivery < 4_000_000_000_000 else None,
        "source": "fapi.binance.com",
    }


# ------------------------------------------------------------------ refresh
async def refresh(symbols: list[str]) -> int:
    """Pull spot (and, where reachable, USD-M) trading rules for `symbols` into Postgres."""
    rows = [parse_spot(e) for e in await gateway.exchange_info(symbols)]
    await futures.probe()
    if futures.mode == "live":
        try:
            info = await futures._fapi("/fapi/v1/exchangeInfo", None, ttl=3600)
            wanted = set(symbols)
            rows += [parse_usdm(e) for e in info.get("symbols", [])
                     if e.get("pair") in wanted and e.get("status") == "TRADING"]
        except Exception as exc:  # reference data is best-effort; spot rules are what matter most
            log.info("futures exchangeInfo unavailable: %s", exc)
    elif futures.mode == "sim":
        rows += [sim_instrument_specs(s, "usdm") for s in symbols]
    return await asyncio.to_thread(db.upsert_instruments, rows)


def read_instruments(symbol: str | None = None) -> pl.DataFrame:
    t = db.instruments
    q = select(*[c for c in t.columns if c.name != "updated_at"], t.c.updated_at).order_by(t.c.symbol, t.c.market)
    if symbol:
        q = q.where((t.c.symbol == symbol) | (t.c.symbol.like(f"{symbol}\\_%", escape="\\")))
    with db.engine().connect() as conn:
        return pl.read_database(q, connection=conn, infer_schema_length=None)


def spec_map(market: str = "spot") -> dict[str, dict]:
    df = read_instruments()
    if df.is_empty():
        return {}
    return {r["symbol"]: r for r in df.filter(pl.col("market") == market).iter_rows(named=True)}


async def specs_for(symbols: list[str]) -> dict[str, dict]:
    """Specs from the warehouse, fetching any missing ones on demand."""
    have = await asyncio.to_thread(spec_map)
    missing = [s for s in symbols if s not in have]
    if missing:
        try:
            await refresh(missing)
            have = await asyncio.to_thread(spec_map)
        except Exception as exc:
            log.info("could not fetch specs for %s: %s", missing, exc)
    return {s: have.get(s) or sim_instrument_specs(s) for s in symbols}


# ------------------------------------------------------------------ order rounding
def _dec(x: float) -> Decimal:
    return Decimal(repr(float(x)))


def round_qty(qty: float, step: float) -> float:
    """Round a quantity toward zero to a multiple of the lot step (never trade more than intended)."""
    if step <= 0:
        return qty
    q = (_dec(abs(qty)) / _dec(step)).to_integral_value(rounding=ROUND_DOWN) * _dec(step)
    return float(q) * (1 if qty >= 0 else -1)


def round_price(price: float, tick: float, side: int = 0) -> float:
    """Round to the tick grid: buys round up, sells round down (the conservative fill), 0 = nearest."""
    if tick <= 0:
        return price
    mode = ROUND_CEILING if side > 0 else ROUND_FLOOR if side < 0 else None
    units = _dec(price) / _dec(tick)
    units = units.to_integral_value(rounding=mode) if mode else units.quantize(Decimal(1))
    return float(units * _dec(tick))


def check_order(qty: float, price: float, spec: dict) -> dict:
    """Make an order exchange-valid. Returns the tradable qty and why anything was rejected."""
    q = round_qty(qty, spec["step_size"])
    notional = abs(q) * price * (spec.get("contract_multiplier") or 1)
    reason = None
    if abs(q) == 0:
        reason = "below one lot step"
    elif abs(q) < spec["min_qty"]:
        reason = "below minimum quantity"
    elif notional < spec["min_notional"]:
        reason = "below minimum order value"
    return {"qty": q if reason is None else 0.0, "requested_qty": qty, "notional": notional,
            "valid": reason is None, "reason": reason,
            "rounding_loss_qty": abs(qty) - abs(q)}


def decimals(step: float) -> int:
    return max(0, -int(math.floor(math.log10(step)))) if step and step < 1 else 0


def now_ms() -> int:
    return int(time.time() * 1000)
