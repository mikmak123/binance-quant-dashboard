"""Persistence layer (SQLAlchemy Core, Postgres in production, SQLite in tests).

Core rather than ORM: the workload is bulk time-series upserts and set-based reads,
which map naturally onto tables + SQL, and stay easy to reason about in review.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    BigInteger, Boolean, Column, DateTime, Double, Integer, MetaData, String, Table, Text,
    UniqueConstraint, create_engine, select, func, Index,
)
from sqlalchemy.engine import Engine

from .config import settings

metadata = MetaData()

klines = Table(
    "klines", metadata,
    Column("symbol", String(20), primary_key=True),
    Column("interval", String(4), primary_key=True),
    Column("open_time", BigInteger, primary_key=True),  # epoch ms, UTC
    Column("open", Double, nullable=False),
    Column("high", Double, nullable=False),
    Column("low", Double, nullable=False),
    Column("close", Double, nullable=False),
    Column("volume", Double, nullable=False),
    Column("quote_volume", Double, nullable=False),
    Column("trades", Integer, nullable=False),
    Column("source", String(64), nullable=False),
    Column("ingested_at", DateTime(timezone=True), nullable=False),
)

ingestion_runs = Table(
    "ingestion_runs", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("started_at", DateTime(timezone=True), nullable=False),
    Column("finished_at", DateTime(timezone=True)),
    Column("status", String(16), nullable=False),  # running | success | partial | failed
    Column("rows_upserted", Integer, nullable=False, default=0),
    Column("source", String(64)),
    Column("message", Text),
)

# Human overrides from the Data Quality screen: mark a bar as bad (excluded from
# analytics) or good (a known-legit outlier, e.g. a real crash - stop flagging it).
data_flags = Table(
    "data_flags", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("symbol", String(20), nullable=False),
    Column("interval", String(4), nullable=False),
    Column("open_time", BigInteger, nullable=False),
    Column("flag", String(8), nullable=False),  # bad | good
    Column("note", Text),
    Column("created_at", DateTime(timezone=True), nullable=False),
    UniqueConstraint("symbol", "interval", "open_time", name="uq_flag_bar"),
)
Index("ix_runs_started", ingestion_runs.c.started_at)

# Reference data ("security master"): exchange trading rules per instrument and market.
instruments = Table(
    "instruments", metadata,
    Column("symbol", String(30), primary_key=True),
    Column("market", String(8), primary_key=True),      # spot | usdm
    Column("base_asset", String(20)),
    Column("quote_asset", String(20)),
    Column("status", String(20)),
    Column("tick_size", Double, nullable=False),         # smallest price increment
    Column("step_size", Double, nullable=False),         # lot size: smallest quantity increment
    Column("min_qty", Double, nullable=False),
    Column("max_qty", Double),
    Column("min_notional", Double, nullable=False),      # minimum order value in quote currency
    Column("contract_multiplier", Double, nullable=False, default=1.0),
    Column("contract_type", String(20)),                 # SPOT | PERPETUAL | CURRENT_QUARTER | ...
    Column("delivery_date", BigInteger),
    Column("source", String(64), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

# Tick data: Binance aggregated trades (one row per aggressor order filled at one price).
agg_trades = Table(
    "agg_trades", metadata,
    Column("symbol", String(20), primary_key=True),
    Column("agg_id", BigInteger, primary_key=True),
    Column("time", BigInteger, nullable=False),          # epoch ms
    Column("price", Double, nullable=False),
    Column("qty", Double, nullable=False),
    Column("is_buyer_maker", Boolean, nullable=False),   # True -> the aggressor SOLD
    Column("source", String(64), nullable=False),
)
Index("ix_agg_trades_symbol_time", agg_trades.c.symbol, agg_trades.c.time)

_engine: Engine | None = None


def engine() -> Engine:
    global _engine
    if _engine is None:
        _engine = create_engine(settings.database_url, pool_pre_ping=True, future=True)
    return _engine


def set_engine(e: Engine) -> None:  # tests
    global _engine
    _engine = e


def init_db() -> None:
    metadata.create_all(engine())


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _insert(table: Table):
    """Dialect-specific INSERT so we can use ON CONFLICT on both Postgres and SQLite."""
    if engine().dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(table)


def upsert_klines(symbol: str, interval: str, rows: list[list], source: str) -> int:
    """Idempotent load: re-running the same window never duplicates bars."""
    if not rows:
        return 0
    ts = now_utc()
    payload = [
        {
            "symbol": symbol, "interval": interval, "open_time": int(r[0]),
            "open": float(r[1]), "high": float(r[2]), "low": float(r[3]), "close": float(r[4]),
            "volume": float(r[5]), "quote_volume": float(r[7]), "trades": int(r[8]),
            "source": source, "ingested_at": ts,
        }
        for r in rows
    ]
    stmt = _insert(klines)
    stmt = stmt.on_conflict_do_update(
        index_elements=["symbol", "interval", "open_time"],
        set_={c: stmt.excluded[c] for c in
              ("open", "high", "low", "close", "volume", "quote_volume", "trades", "source", "ingested_at")},
    )
    with engine().begin() as conn:
        for i in range(0, len(payload), 1000):
            conn.execute(stmt, payload[i:i + 1000])
    return len(payload)


def latest_open_time(symbol: str, interval: str) -> int | None:
    with engine().connect() as conn:
        return conn.execute(
            select(func.max(klines.c.open_time)).where(
                klines.c.symbol == symbol, klines.c.interval == interval)
        ).scalar()


def upsert_flag(symbol: str, interval: str, open_time: int, flag: str, note: str | None) -> None:
    stmt = _insert(data_flags).values(
        symbol=symbol, interval=interval, open_time=open_time, flag=flag, note=note, created_at=now_utc())
    stmt = stmt.on_conflict_do_update(
        index_elements=["symbol", "interval", "open_time"],
        set_={"flag": stmt.excluded.flag, "note": stmt.excluded.note, "created_at": stmt.excluded.created_at},
    )
    with engine().begin() as conn:
        conn.execute(stmt)


def delete_flag(symbol: str, interval: str, open_time: int) -> None:
    with engine().begin() as conn:
        conn.execute(data_flags.delete().where(
            data_flags.c.symbol == symbol, data_flags.c.interval == interval,
            data_flags.c.open_time == open_time))


def upsert_instruments(rows: list[dict]) -> int:
    if not rows:
        return 0
    ts = now_utc()
    payload = [{**r, "updated_at": ts} for r in rows]
    stmt = _insert(instruments)
    stmt = stmt.on_conflict_do_update(
        index_elements=["symbol", "market"],
        set_={c.name: stmt.excluded[c.name] for c in instruments.columns if c.name not in ("symbol", "market")})
    with engine().begin() as conn:
        conn.execute(stmt, payload)
    return len(payload)


def insert_agg_trades(symbol: str, trades: list[dict], source: str) -> int:
    """Idempotent: aggregate-trade ids are unique per symbol, so re-inserting is a no-op."""
    if not trades:
        return 0
    payload = [{"symbol": symbol, "agg_id": int(t["a"]), "time": int(t["T"]), "price": float(t["p"]),
                "qty": float(t["q"]), "is_buyer_maker": bool(t["m"]), "source": source} for t in trades]
    stmt = _insert(agg_trades).on_conflict_do_nothing(index_elements=["symbol", "agg_id"])
    with engine().begin() as conn:
        for i in range(0, len(payload), 5000):
            conn.execute(stmt, payload[i:i + 5000])
    return len(payload)
