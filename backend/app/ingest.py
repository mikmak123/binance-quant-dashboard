"""Scheduled ingestion pipeline: Binance -> Postgres.

* First run backfills BACKFILL_DAYS of daily bars and BACKFILL_HOURS of hourly bars.
* Later runs are incremental: they resume from the latest stored bar (re-fetching it,
  because the most recent bar is still forming and its values change until it closes).
* Each run is logged in `ingestion_runs` so ops can see freshness/failures in the UI.
* Upserts make every run idempotent - safe to retry, safe to run twice.
"""
from __future__ import annotations

import asyncio
import logging
import time

from sqlalchemy import update

from . import db
from .binance import BinanceError, Unreachable, gateway
from .config import settings
from .simulator import INTERVAL_MS

log = logging.getLogger(__name__)

INGEST_INTERVALS = {"1d": lambda: settings.backfill_days * 86_400_000,
                    "1h": lambda: settings.backfill_hours * 3_600_000}

_lock = asyncio.Lock()


async def run_once() -> dict:
    """One pipeline pass across the universe. Returns a summary."""
    if _lock.locked():
        return {"status": "skipped", "message": "a run is already in progress"}
    async with _lock:
        await gateway.probe()  # re-check connectivity (may flip sim -> live)
        started = db.now_utc()
        # Never let simulated bars mix with real ones in the warehouse:
        #  - live: purge any simulated rows (they get re-backfilled with real data)
        #  - sim : if real history exists, keep it untouched and skip this run
        with db.engine().begin() as conn:
            if gateway.mode == "live":
                conn.execute(db.klines.delete().where(db.klines.c.source == "simulator"))
            else:
                has_real = conn.execute(
                    db.klines.select().where(db.klines.c.source != "simulator").limit(1)).first()
                if has_real:
                    conn.execute(db.ingestion_runs.insert().values(
                        started_at=started, finished_at=db.now_utc(), status="skipped",
                        rows_upserted=0, source="simulator",
                        message=f"Binance unreachable ({gateway.last_error}); kept existing real data"))
                    return {"status": "skipped", "message": "Binance unreachable; kept real data"}
        with db.engine().begin() as conn:
            run_id = conn.execute(db.ingestion_runs.insert().values(
                started_at=started, status="running", rows_upserted=0,
                source=gateway.active_endpoint)).inserted_primary_key[0]

        total, errors = 0, []
        now_ms = int(time.time() * 1000)
        for symbol in settings.universe:
            for interval, lookback in INGEST_INTERVALS.items():
                try:
                    last = await asyncio.to_thread(db.latest_open_time, symbol, interval)
                    start = last if last is not None else now_ms - lookback()
                    rows = await gateway.klines_range(symbol, interval, start)
                    source = gateway.active_endpoint
                    total += await asyncio.to_thread(db.upsert_klines, symbol, interval, rows, source)
                except (BinanceError, Unreachable) as exc:
                    errors.append(f"{symbol} {interval}: {getattr(exc, 'message', str(exc))}")
                except Exception as exc:  # keep the pipeline alive; report it
                    log.exception("ingest failed for %s %s", symbol, interval)
                    errors.append(f"{symbol} {interval}: {type(exc).__name__}: {exc}")

        # reference data: exchange trading rules (tick size, lot size, min order value)
        try:
            from . import instruments
            total += await instruments.refresh(list(dict.fromkeys(settings.universe + settings.tick_symbols)))
        except Exception as exc:
            errors.append(f"instruments: {type(exc).__name__}: {exc}")

        n_jobs = len(settings.universe) * len(INGEST_INTERVALS)
        status = "success" if not errors else ("failed" if len(errors) == n_jobs else "partial")
        with db.engine().begin() as conn:
            conn.execute(update(db.ingestion_runs).where(db.ingestion_runs.c.id == run_id).values(
                finished_at=db.now_utc(), status=status, rows_upserted=total,
                source=gateway.active_endpoint, message="; ".join(errors)[:4000] or None))
        log.info("ingestion run %s: %s, %s rows", run_id, status, total)
        return {"id": run_id, "status": status, "rows_upserted": total, "errors": errors}


async def scheduler_loop(stop: asyncio.Event) -> None:
    """Minimal in-process scheduler. In production this would be Airflow/cron/K8s CronJob;
    for a self-contained take-home, a supervised asyncio loop keeps the moving parts low."""
    while not stop.is_set():
        try:
            await run_once()
        except Exception:
            log.exception("ingestion run crashed")
        try:
            await asyncio.wait_for(stop.wait(), timeout=settings.ingest_interval_seconds)
        except asyncio.TimeoutError:
            pass


def interval_ms(interval: str) -> int:
    return INTERVAL_MS[interval]
