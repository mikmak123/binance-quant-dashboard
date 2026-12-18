"""Application settings, read once from environment variables.

Kept dependency-free on purpose (no pydantic-settings) so the container stays small.
Every setting has a sane default, so the stack runs with zero configuration.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _list(name: str, default: str) -> list[str]:
    raw = os.getenv(name, default)
    return [s.strip().upper() for s in raw.split(",") if s.strip()]


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    # Postgres in docker-compose; SQLite works for local dev / tests.
    database_url: str = os.getenv(
        "DATABASE_URL", "postgresql+psycopg://quant:quant@localhost:5432/quant"
    )

    # "auto": use live Binance data, fall back to the simulator if every endpoint is unreachable.
    # "live": never simulate (errors surface instead).  "sim": always simulate (fully offline demo).
    data_mode: str = os.getenv("DATA_MODE", "auto").lower()

    # REST endpoints tried in order. data-api.binance.vision is Binance's public
    # market-data-only host and, unlike api.binance.com, is not geo-blocked in the US.
    # Binance.US is the last resort (fewer pairs, but reachable from US IPs).
    rest_endpoints: list[str] = field(
        default_factory=lambda: [
            e.strip()
            for e in os.getenv(
                "BINANCE_REST_ENDPOINTS",
                "https://data-api.binance.vision,https://api.binance.com,https://api.binance.us",
            ).split(",")
            if e.strip()
        ]
    )
    ws_endpoints: list[str] = field(
        default_factory=lambda: [
            e.strip()
            for e in os.getenv(
                "BINANCE_WS_ENDPOINTS",
                "wss://data-stream.binance.vision:443,wss://stream.binance.com:9443,wss://stream.binance.us:9443",
            ).split(",")
            if e.strip()
        ]
    )
    # USD-M futures (funding rates). Geo-blocked in some regions; the feature degrades gracefully.
    futures_endpoint: str = os.getenv("BINANCE_FUTURES_ENDPOINT", "https://fapi.binance.com")
    # Binance's public file archive (daily/monthly zipped CSVs). Used when the live futures API is
    # geo-blocked: the data lags by ~1 day, but it is the same exchange data.
    archive_base: str = os.getenv("BINANCE_ARCHIVE_BASE", "https://data.binance.vision")

    # Universe the ingestion pipeline maintains in Postgres.
    universe: list[str] = field(
        default_factory=lambda: _list(
            "UNIVERSE",
            "BTCUSDT,ETHUSDT,SOLUSDT,BNBUSDT,XRPUSDT,ADAUSDT,DOGEUSDT,AVAXUSDT,LINKUSDT,LTCUSDT",
        )
    )
    benchmark: str = os.getenv("BENCHMARK", "BTCUSDT").upper()
    backfill_days: int = _int("BACKFILL_DAYS", 730)
    backfill_hours: int = _int("BACKFILL_HOURS", 24 * 30)
    ingest_interval_seconds: int = _int("INGEST_INTERVAL_SECONDS", 300)
    http_timeout_seconds: float = float(os.getenv("HTTP_TIMEOUT_SECONDS", "8"))

    # Tick data (Binance aggregated trades) kept for a rolling window, for intraday research.
    tick_symbols: list[str] = field(default_factory=lambda: _list("TICK_SYMBOLS", "BTCUSDT,ETHUSDT,SOLUSDT"))
    tick_retention_hours: int = _int("TICK_RETENTION_HOURS", 24)
    tick_backfill_minutes: int = _int("TICK_BACKFILL_MINUTES", 60)
    tick_interval_seconds: int = _int("TICK_INTERVAL_SECONDS", 30)
    tick_max_pages_per_run: int = _int("TICK_MAX_PAGES_PER_RUN", 120)  # x1000 trades


settings = Settings()
