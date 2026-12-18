"""Paper-trading blotter: turns the CTA strategy's target weights into exchange-valid fills and
keeps the books the way an operations / P&L team would.

Per rebalance bar t (target weights are set at bar t's close):
  1. Mark the book to market:     NAV_t = cash + sum(qty_i x price_i,t)
  2. Target quantity:             w_i x NAV_t / price_i,t, rounded toward zero to the lot step
  3. Skip the trade if it is smaller than the rebalance band (to avoid churn) or the exchange
     minimum (min qty / min notional): those are real constraints a backtest in weights ignores
  4. Fill price = close +/- slippage, rounded to the tick grid against us (buys up, sells down)
  5. Fee = fee_bps x filled notional
  6. Lot accounting: a fill that reduces a position closes open lots (FIFO or LIFO) and realises
     P&L; anything beyond flips the position and opens a new lot

Bookkeeping identity checked on every run (any lot-matching method gives the same total):
  NAV_end - NAV_start  ==  realised P&L + unrealised P&L - fees
(slippage is inside realised/unrealised, because lots are booked at the actual fill price).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import numpy as np

from .analytics import _f, drawdown, perf_metrics, trend_weights
from .instruments import decimals, round_price, round_qty

EPS = 1e-12


@dataclass
class Lot:
    lot_id: int
    symbol: str
    side: int          # +1 long, -1 short
    qty: float         # always positive
    price: float       # entry (fill) price = cost basis per unit
    time: int


@dataclass
class Book:
    method: str = "FIFO"
    open: dict[str, list[Lot]] = field(default_factory=dict)
    closed: list[dict] = field(default_factory=list)
    realized: dict[str, float] = field(default_factory=dict)
    _next_id: int = 1

    def fill(self, symbol: str, dq: float, px: float, t: int) -> None:
        """Apply a signed quantity at price px."""
        lots = self.open.setdefault(symbol, [])
        side = 1 if dq > 0 else -1
        remaining = abs(dq)
        while remaining > EPS and lots and lots[0].side != side:
            lot = lots[0] if self.method == "FIFO" else lots[-1]
            take = min(lot.qty, remaining)
            pnl = (px - lot.price) * take * lot.side
            self.realized[symbol] = self.realized.get(symbol, 0.0) + pnl
            self.closed.append({"lot_id": lot.lot_id, "symbol": symbol, "side": "long" if lot.side > 0 else "short",
                                "qty": take, "entry_price": lot.price, "entry_time": lot.time,
                                "exit_price": px, "exit_time": t, "pnl": pnl,
                                "return": (px / lot.price - 1) * lot.side,
                                "holding_days": (t - lot.time) / 86_400_000})
            lot.qty -= take
            remaining -= take
            if lot.qty <= EPS:
                lots.remove(lot)
        if remaining > EPS:
            lots.append(Lot(self._next_id, symbol, side, remaining, px, t))
            self._next_id += 1

    def unrealized(self, symbol: str, mark: float) -> float:
        return sum((mark - l.price) * l.qty * l.side for l in self.open.get(symbol, []))


def run_blotter(closes, specs: dict[str, dict], *, nav0: float = 1_000_000, signal: str = "ewmac",
                target_vol: float = 0.20, max_leverage: float = 2.0, allow_short: bool = True,
                rebalance_days: int = 1, fee_bps: float = 10.0, slippage_bps: float = 2.0,
                band_pct: float = 0.25, lot_method: str = "FIFO") -> dict[str, Any]:
    tw = trend_weights(closes, signal, target_vol, max_leverage, allow_short, rebalance_days)
    times, syms, W, P = tw["times"], tw["symbols"], tw["weights"], tw["closes"]
    T, n = W.shape
    start = tw["first_live"]

    book = Book(method=lot_method.upper())
    qty = np.zeros(n)
    cash = nav0
    fees = np.zeros(n)
    slip_cost = np.zeros(n)
    traded_notional = 0.0
    fills: list[dict] = []
    skipped = {"band": 0, "min_notional": 0, "lot_step": 0}
    drift_bps: list[float] = []
    nav_hist, gross_hist, time_hist = [], [], []
    mtm = np.zeros((T - start, n))           # daily mark-to-market P&L per market (gross of costs)
    cost_daily = np.zeros((T - start, n))

    for k, t in enumerate(range(start, T)):
        px = P[t]
        if k:
            mtm[k] = qty * (px - P[t - 1])
        nav = cash + float(qty @ px)
        if t % rebalance_days == 0 or rebalance_days == 1:
            target_w = W[t]
            for i, s in enumerate(syms):
                spec = specs[s]
                target_q = round_qty(target_w[i] * nav / px[i], spec["step_size"])
                dq = round_qty(target_q - qty[i], spec["step_size"])
                notional = abs(dq) * px[i]
                if abs(dq) < EPS:
                    if abs(target_w[i] * nav / px[i] - qty[i]) > EPS:
                        skipped["lot_step"] += 1
                    continue
                if notional < band_pct / 100 * nav:
                    skipped["band"] += 1
                    continue
                if notional < spec["min_notional"] or abs(dq) < spec["min_qty"]:
                    skipped["min_notional"] += 1
                    continue
                side = 1 if dq > 0 else -1
                fill_px = round_price(px[i] * (1 + side * slippage_bps / 1e4), spec["tick_size"], side)
                fee = abs(dq) * fill_px * fee_bps / 1e4
                cash -= dq * fill_px + fee
                fees[i] += fee
                slip_cost[i] += abs(dq) * abs(fill_px - px[i])
                cost_daily[k, i] += fee + abs(dq) * abs(fill_px - px[i])
                traded_notional += abs(dq) * fill_px
                book.fill(s, dq, fill_px, int(times[t]))
                qty[i] += dq
                fills.append({"time": int(times[t]), "symbol": s, "side": "BUY" if side > 0 else "SELL",
                              "qty": abs(dq), "price": fill_px, "notional": abs(dq) * fill_px, "fee": fee,
                              "slippage_cost": abs(dq) * abs(fill_px - px[i]),
                              "position_after": qty[i]})
            nav_after = cash + float(qty @ px)
            if nav_after > 0:
                actual_w = qty * px / nav_after
                drift_bps.append(float(np.abs(actual_w - target_w).sum() * 1e4))
        nav = cash + float(qty @ px)
        nav_hist.append(nav)
        gross_hist.append(float(np.abs(qty * px).sum() / nav) if nav else 0.0)
        time_hist.append(int(times[t]))

    last_px = P[-1]
    nav_end = nav_hist[-1]
    realized = np.array([book.realized.get(s, 0.0) for s in syms])
    unreal = np.array([book.unrealized(s, last_px[i]) for i, s in enumerate(syms)])
    components = float(realized.sum() + unreal.sum() - fees.sum())
    nav_change = nav_end - nav0

    qd = {s: decimals(specs[s]["step_size"]) for s in syms}       # quantity decimals per market

    positions, open_lots = [], []
    for i, s in enumerate(syms):
        lots = book.open.get(s, [])
        if lots:
            basis = sum(l.qty * l.price for l in lots) / sum(l.qty for l in lots)
        positions.append({
            "symbol": s, "qty": round(float(qty[i]), qd[s]), "avg_cost": _f(basis, 8) if lots else None, "mark": _f(last_px[i], 8),
            "market_value": _f(qty[i] * last_px[i], 2), "weight": _f(qty[i] * last_px[i] / nav_end, 4),
            "target_weight": _f(W[-1, i], 4), "open_lots": len(lots),
            "realized": _f(realized[i], 2), "unrealized": _f(unreal[i], 2), "fees": _f(fees[i], 2),
            "slippage": _f(slip_cost[i], 2), "total_pnl": _f(realized[i] + unreal[i] - fees[i], 2),
            "tick_size": specs[s]["tick_size"], "step_size": specs[s]["step_size"],
            "min_notional": specs[s]["min_notional"],
        })
        for l in lots:
            open_lots.append({"lot_id": l.lot_id, "symbol": s, "side": "long" if l.side > 0 else "short",
                              "qty": round(l.qty, qd[s]), "entry_price": _f(l.price, 8), "entry_time": l.time,
                              "mark": _f(last_px[i], 8), "cost_basis": _f(l.qty * l.price, 2),
                              "unrealized": _f((last_px[i] - l.price) * l.qty * l.side, 2),
                              "age_days": _f((int(times[-1]) - l.time) / 86_400_000, 1)})

    closed = book.closed
    wins = [c for c in closed if c["pnl"] > 0]
    nav_arr = np.array(nav_hist)
    rets = nav_arr[1:] / nav_arr[:-1] - 1
    cum_net = np.cumsum(mtm - cost_daily, axis=0)
    years = (time_hist[-1] - time_hist[0]) / (365 * 86_400_000) or 1

    return {
        "params": {"nav0": nav0, "signal": signal, "target_vol": target_vol, "max_leverage": max_leverage,
                   "allow_short": allow_short, "rebalance_days": rebalance_days, "fee_bps": fee_bps,
                   "slippage_bps": slippage_bps, "band_pct": band_pct, "lot_method": book.method},
        "summary": {
            "nav_start": nav0, "nav_end": _f(nav_end, 2), "total_pnl": _f(nav_change, 2),
            "return": _f(nav_end / nav0 - 1), "realized": _f(realized.sum(), 2), "unrealized": _f(unreal.sum(), 2),
            "fees": _f(fees.sum(), 2), "slippage": _f(slip_cost.sum(), 2), "fills": len(fills),
            "fills_per_day": _f(len(fills) / max(len(time_hist), 1), 2),
            "turnover_ann": _f(traded_notional / np.mean(nav_arr) / years, 2),
            "open_lots": len(open_lots), "closed_lots": len(closed),
            "closed_lot_win_rate": _f(len(wins) / len(closed), 4) if closed else None,
            "avg_holding_days": _f(np.mean([c["holding_days"] for c in closed]), 1) if closed else None,
            "skipped_orders": skipped,
            "avg_rounding_drift_bps": _f(np.mean(drift_bps), 2) if drift_bps else None,
        },
        "metrics": perf_metrics(rets, 365),
        "reconciliation": {
            "nav_change": _f(nav_change, 6), "realized_plus_unrealized_minus_fees": _f(components, 6),
            "difference": _f(nav_change - components, 6),
            "reconciles": bool(abs(nav_change - components) < 0.01),
        },
        "timeline": {"time": time_hist, "nav": [_f(v, 2) for v in nav_hist],
                     "drawdown": [_f(v) for v in drawdown(nav_arr)], "gross": [_f(v, 4) for v in gross_hist],
                     "cum_pnl": {s: [_f(v, 2) for v in cum_net[:, i]] for i, s in enumerate(syms)}},
        "positions": positions,
        "open_lots": sorted(open_lots, key=lambda x: (x["symbol"], x["lot_id"])),
        "closed_lots": [{**c, "qty": round(c["qty"], qd[c["symbol"]]), "entry_price": _f(c["entry_price"], 8), "exit_price": _f(c["exit_price"], 8),
                         "pnl": _f(c["pnl"], 2), "return": _f(c["return"]), "holding_days": _f(c["holding_days"], 1)}
                        for c in closed[-300:][::-1]],
        "fills": [{**f, "qty": round(f["qty"], qd[f["symbol"]]), "position_after": round(float(f["position_after"]), qd[f["symbol"]]),
                   "price": _f(f["price"], 8), "notional": _f(f["notional"], 2), "fee": _f(f["fee"], 4),
                   "slippage_cost": _f(f["slippage_cost"], 4)} for f in fills[-500:][::-1]],
        "fill_count_by_symbol": {s: sum(1 for f in fills if f["symbol"] == s) for s in syms},
    }
