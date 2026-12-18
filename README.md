# Quant Desk: Crypto Market Analytics on Binance Data

A containerised full-stack app for the questions a systematic (managed-futures style) fund's trading, research, risk and operations
teams ask about a crypto book: spot *and* perpetual futures.
**Python (FastAPI + Polars) backend · Angular/TypeScript frontend · PostgreSQL · WebSockets · Docker Compose.**

```bash
docker compose up --build        # then open http://localhost:8080
```

That's the only step. There are no API keys, accounts or local installs beyond Docker. The first start takes a few minutes while
images build (the backend test suite runs inside the build) and the pipeline backfills two years of history.

**One-click alternatives**

| | |
|---|---|
| Windows | double-click `start-windows.cmd`: checks Docker, starts Docker Desktop if needed, builds, opens the browser |
| macOS / Linux | `./start.sh` |
| No Docker available | double-click `start-local-windows.cmd`: Python 3.11+ only, SQLite instead of Postgres, prebuilt UI served by the API at http://localhost:8000 |

Tested end to end on Windows 11 with Docker Desktop 29 and Python 3.12, from a US network: spot data comes live from
`data-api.binance.vision`, and futures data falls back to Binance's public archive because the live futures API is geo-blocked there.

| | |
|---|---|
| App | http://localhost:8080 |
| Interactive API docs (OpenAPI) | http://localhost:8080/api/docs |
| Run fully offline (built-in simulator) | `DATA_MODE=sim docker compose up --build` |
| Run tests | `make test` (they also run during the backend image build) |
| Stop / wipe | `docker compose down` / `docker compose down -v` |

Works on macOS (Intel and Apple Silicon), Linux and Windows (Docker Desktop/WSL2). All base images are multi-arch.

---

## What it does

| Screen | Question it answers | Highlights |
|---|---|---|
| **Market Overview** | *What is the market doing right now, and where is the liquidity?* | 24h breadth (advancers/decliners), volume-weighted move, volume concentration (top-10 share, HHI), movers, sortable liquidity table with spreads |
| **Asset Analytics** | *What's the trend, volatility and positioning for this asset?* | Candles with SMA/Bollinger/VWAP, volume, RSI; realised vol, ATR, drawdown; **perpetual funding rates** (cost of leverage / crowding signal) |
| **Futures & Carry** | *What does the futures market say: who is paying to be long, and is positioning crowded?* | Perpetual vs spot **basis**, **funding** (carry) with annualised 7d/30d averages, **open interest**, long/short and taker ratios, a 7-day **price-vs-OI regime** read (new longs / short covering / new shorts / long liquidation), the **term structure** of quarterly contracts with annualised cash-and-carry, and a cross-market **carry table** |
| **Live Microstructure** | *What would it cost to trade size right now?* | Streaming order book + trade tape over WebSocket; spread, **microprice**, **book imbalance**, aggressor flow; **market-impact / slippage** estimate for $50k–$1M orders |
| **Portfolio Risk** | *How much can we lose, and where does the risk come from?* | Sharpe/Sortino/Calmar, max drawdown, beta; **historical and parametric VaR/CVaR** in $; **Euler risk contributions** vs weights; correlation heatmap; rolling vol; **beta-implied stress scenarios**; worst-day historical stress; **bootstrap Monte Carlo** fan chart |
| **Trend Portfolio (CTA)** | *How would a diversified, volatility-targeted trend program have done?* | Three trend signals (time-series momentum, EWMA crossovers, channel breakout) across the universe; **inverse-volatility sizing** with a **portfolio vol target** (rolling covariance) and a **gross-leverage cap**; equity vs BTC and equal-weight buy & hold; realised vol vs target; gross/net exposure; position heatmap; **monthly returns table**; **crisis behaviour** ("smile") vs BTC; attribution by market |
| **Paper Blotter & P&L** | *What would running this book actually have looked like, and does the P&L tie out?* | The trend portfolio as a paper-trading book: **exchange-valid orders** (lot-step and tick rounding, minimum order value), slippage and fees, a rebalance band, **FIFO/LIFO lot accounting** with cost basis, **realized vs unrealized P&L**, **attribution by market**, positions / open lots / closed lots / fills tabs with CSV export, and a **reconciliation** check (NAV change = realized + unrealized − fees, to the cent) |
| **Tick Data** | *What does intraday order flow say about liquidity and price impact?* | A rolling 24h store of every aggregated trade for a few markets. Bars resampled from ticks, **order-flow imbalance**, **Kyle's lambda** (bps of price impact per $1M of net aggressive flow), the **volatility signature plot**, trade-size distribution and largest prints |
| **Single-Asset Backtest** | *Would this signal have made money after costs?* | Trend (SMA crossover), mean-reversion (RSI) and momentum (Donchian breakout); next-bar execution (no look-ahead), fees on turnover, optional shorts; equity vs buy & hold, drawdown, trade blotter |
| **Data Quality & Pipeline** | *Can we trust the data feeding all of the above?* | **Reference data** (contract specs: tick size, lot step, min qty, min order value, futures contract type and delivery), scheduled ingestion run log, warehouse coverage and freshness, validation checks (gaps, duplicates, OHLC integrity, zero volume, stale prices, robust-z outliers), and **human overrides**: mark a bar *bad* (excluded from risk and backtests) or *good* (a real move, stop flagging it) |

## Architecture

```
                         ┌──────────────────────────── docker compose ────────────────────────────┐
 Browser ──:8080──► nginx (frontend container)                                                    │
   │                 ├─ /        → Angular SPA (static, built in a multi-stage image)             │
   │                 ├─ /api/*   → backend:8000  (REST)                                           │
   └─ WebSocket ───► └─ /ws/*    → backend:8000  (upgrade)                                        │
                                   │                                                              │
                     FastAPI backend (Python 3.13, Polars)                                                │
                      ├─ Binance gateway: endpoint failover · TTL cache · auto-fallback to sim    │
                      ├─ Stream hub: 1 upstream WS per symbol → fan-out to N browser sockets      │
                      ├─ Ingestion scheduler: incremental, idempotent upserts every 5 min ──► PostgreSQL 16
                      └─ Analytics (pure Polars/NumPy functions, unit-tested)  ◄── warehouse-first reads
                                   │                                                              │
                                   ▼                                                              │
                     Binance public market data (REST + WebSocket, no API key)                    │
                         └─────────────────────────────────────────────────────────────────────────┘
```

**Request flow for analytics.** Risk and backtest requests read from Postgres when the pipeline already covers the window. That path is
fast, consistent across users, and drops bars an analyst flagged as bad. Any other symbol or window falls back to the Binance API on
demand, so nothing is limited to the ingested universe.

## Design decisions worth discussing

- **Futures data in the US.** Binance's live futures API (`fapi.binance.com`) returns HTTP 451 to US IP addresses, and the
  spot workarounds don't cover futures. The futures layer therefore chains **live API → Binance's public file archive
  (`data.binance.vision`, zipped daily/monthly CSVs, about 1 day behind) → "unavailable"**. Rather than fake futures next to real spot
  data, it states plainly when nothing is reachable. Live-only views (term structure, real-time premium) are hidden in archive mode,
  and the UI shows the "as of" date.
- **Contract specs as reference data.** Exchange trading rules (`PRICE_FILTER.tickSize`, `LOT_SIZE.stepSize/minQty`,
  `NOTIONAL.minNotional`, plus contract type and delivery date for USD-M futures) are parsed from `exchangeInfo` and kept in
  an `instruments` table that every pipeline run refreshes. Order rounding uses `Decimal`, so 0.1 + 0.2 never becomes an invalid
  quantity. Quantities round toward zero, and fill prices round against us (buys up, sells down).
- **Lots and P&L that tie out.** The blotter books every fill as a lot. Reducing a position closes lots FIFO or LIFO and realises
  P&L; going through zero flips into a new lot. Each run verifies the accounting identity
  `NAV_end − NAV_start = realized + unrealized − fees`. Slippage needs no separate term because lots are booked at the actual fill
  price. FIFO and LIFO give the same total and a different realized/unrealized split, and the tests check both.
- **Tick ingestion that can't miss trades.** The tick loop runs every 30 s, separately from the bar pipeline. It finds its starting
  trade id once by time window, then pages forward by Binance's aggregate-trade id, so a restart resumes exactly where it stopped
  and nothing is stored twice. Older ticks are pruned to the retention window. Tick analytics use Polars `group_by_dynamic`.
- **CTA-style sizing.** Positions are sized by risk, not dollars. Each market gets `forecast / N × target_vol / σ`, then the whole
  book is scaled so that its ex-ante volatility, from a rolling covariance matrix, hits the target, capped at a maximum gross
  leverage. Tests check that realised vol lands near the target, that the leverage cap holds, and that shocking the last price doesn't
  change that bar's position (no look-ahead).

- **Geo-blocking is handled, not ignored.** `api.binance.com` returns HTTP 451 to US IP addresses. The gateway tries Binance's
  market-data-only host (`data-api.binance.vision`) first, then the global host, then Binance.US. It remembers which one worked. The
  WebSocket side does the same with `data-stream.binance.vision`.
- **Graceful degradation.** The live stream degrades from Binance WebSocket to REST polling (when a corporate proxy blocks WebSockets)
  and then to the simulator. In `DATA_MODE=auto`, if no Binance host is reachable at all, the backend serves synthetic data with the
  same shapes, and the UI shows a **SIMULATED** banner. It switches back to live data on its own once connectivity returns.
  Simulated bars are **never mixed** into a warehouse that holds real data.
- **Correctness guards in the quant code.** Signals trade on the *next* bar (a test asserts no look-ahead). Fees are charged on
  turnover. Annualisation uses 365 days because crypto trades 24/7. VaR is reported both historically (no distribution assumption) and
  parametrically, with CVaR alongside. Monte Carlo resamples whole dates, which keeps the cross-asset correlation and fat tails.
- **An idempotent pipeline.** It uses upserts keyed on `(symbol, interval, open_time)` and re-fetches the still-forming latest bar.
  Every run is logged with its status (`success` / `partial` / `failed` / `skipped`) and row counts, so failures are visible rather
  than silent.
- **Polars for all data handling.** Time series are Polars DataFrames with an Int64 epoch-ms `time` column (no
  index to keep in sync). Indicators, signals and data-quality checks are **Polars expressions** (`rolling_*`, `ewm_*`,
  `diff`, `shift`), so each one is computed in a single columnar, multi-threaded pass. Multi-asset histories are aligned with an
  inner **join** on time, monthly returns use a **group_by**, warehouse reads go straight from Postgres into Polars with
  `pl.read_database`, and analyst "bad bar" flags are removed with an **anti-join**. NumPy is used only for the linear algebra
  (covariance, matrix products) and the few rules that are inherently sequential (stateful entry/exit). The service has no pandas
  dependency, and a test enforces that.
- **Pure analytics module.** `backend/app/analytics.py` has no I/O at all. It is unit-tested with known-answer cases: drawdown math,
  slippage walking the book, risk contributions summing to 100%, beta of the benchmark = 1, injected data-quality faults detected.
- **Pragmatic frontend.** Standalone Angular components with signals and zoneless change detection, and one charting library
  (ECharts). The UI is functional and information-dense, the way an internal tool should be.
- **Few moving parts on purpose.** The scheduler is an in-process asyncio loop. At production scale it would be Airflow, cron or a K8s
  CronJob, and the cache would be Redis, but for a self-contained deliverable fewer services means fewer ways for it to fail on a
  reviewer's laptop.

## Configuration

All optional. Copy `.env.example` to `.env`, or pass the variables inline.

| Variable | Default | Meaning |
|---|---|---|
| `DATA_MODE` | `auto` | `auto` (live, fall back to sim) · `live` (never simulate) · `sim` (offline demo) |
| `PORT` | `8080` | Host port for the UI and API |
| `UNIVERSE` | 10 large-cap USDT pairs | Symbols the pipeline maintains in Postgres |
| `BACKFILL_DAYS` | `730` | Daily history loaded on first run (hourly: 30 days) |
| `INGEST_INTERVAL_SECONDS` | `300` | Pipeline schedule |
| `TICK_SYMBOLS` | `BTCUSDT,ETHUSDT,SOLUSDT` | Markets whose individual trades are stored |
| `TICK_RETENTION_HOURS` / `TICK_BACKFILL_MINUTES` | `24` / `60` | Rolling tick window / history fetched on first start |
| `BINANCE_REST_ENDPOINTS` / `BINANCE_WS_ENDPOINTS` | see `config.py` | Failover order |

## API (selection, full schema at `/api/docs`)

```
GET  /api/market/overview            24h breadth, liquidity, movers
GET  /api/market/klines              OHLCV + indicators + stats       ?symbol=ETHUSDT&interval=1h&limit=500
GET  /api/market/orderbook           spread, microprice, imbalance, depth bands, slippage   ?notionals=1e5,1e6
GET  /api/market/funding             perp funding history + annualised carry
GET  /api/futures/overview           basis, funding, open interest, positioning, regime, term structure   ?symbol=ETHUSDT
GET  /api/futures/carry              funding carry + OI change across the universe
POST /api/cta/backtest               {"signal": "ewmac", "target_vol": 0.2, "max_leverage": 2, "symbols": [...]}
GET  /api/instruments                contract specs (reference data)      ?symbol=BTCUSDT
POST /api/blotter/run                {"nav": 1e6, "lot_method": "FIFO", "slippage_bps": 2, "band_pct": 0.25, ...}
GET  /api/ticks/summary              tick analytics                       ?symbol=BTCUSDT&minutes=60&bucket=1m
GET  /api/ticks/coverage             what's stored, lag, last ingestion
POST /api/risk/portfolio             {"weights": {"BTCUSDT": .5, "ETHUSDT": .5}, "lookback_days": 365, ...}
POST /api/backtest                   {"symbol": "SOLUSDT", "strategy": "breakout", "fee_bps": 10, ...}
GET  /api/quality/report | /coverage | /runs     POST /api/quality/runs (trigger)  POST|DELETE /api/quality/flags
WS   /ws/market/{symbol}             book / trades / ticker / status messages
```

## Project layout

```
backend/
  app/
    main.py          FastAPI app, lifespan (DB init, scheduler), WebSocket route
    config.py        env-driven settings
    binance.py       REST gateway: failover, caching, sim fallback
    futures.py       perp futures: live fapi -> public archive (zipped CSVs) -> unavailable
    instruments.py   contract specs from exchangeInfo, Decimal-exact order rounding and validation
    blotter.py       paper-trading book: lot-aware fills, FIFO/LIFO lots, attribution, reconciliation
    ticks.py         aggregated-trade ingestion (id-paged) + Polars tick analytics
    stream.py        WebSocket hub: Binance WS -> REST poll -> sim
    ingest.py        scheduled Binance -> Postgres pipeline
    db.py            SQLAlchemy Core schema + dialect-aware upserts
    data.py          warehouse-first loading: pl.read_database, anti-join on 'bad' flags, time alignment
    analytics.py     indicators, performance, risk, VaR, Monte Carlo, backtests, CTA trend portfolio, order book, data quality
    simulator.py     one-factor synthetic market (offline mode)
    routers/         market.py · analysis.py · futures.py · quality.py · trading.py
  tests/             analytics · trading (specs, lots, blotter, ticks) · gateway + futures + tick paging against mocked Binance · end-to-end API
prebuilt-ui/         built frontend, served by the API in no-Docker mode (STATIC_DIR)
start-windows.cmd · start.sh · start-local-windows.cmd   one-click launchers
frontend/
  src/app/core/      API client, chart wrapper, formatters, KPI/panel components
  src/app/pages/     overview · asset · live · futures · risk · cta · blotter · backtest · ticks · quality
  nginx.conf         SPA + reverse proxy for /api and /ws
docker-compose.yml   db · backend · frontend, with health-checked startup ordering
.github/workflows/   CI: tests, frontend build, image build + smoke test
```

## Local development (without Docker)

```bash
# backend (needs a Postgres, or use SQLite: DATABASE_URL=sqlite:///./dev.db)
cd backend && pip install -r requirements.txt -r requirements-dev.txt
uvicorn app.main:app --reload --port 8000
# frontend (proxies /api and /ws to :8000)
cd frontend && npm ci && npm start          # http://localhost:4200
```

## Limitations and next steps

- Risk is computed on spot close-to-close returns with fixed weights. Next would be position-level P&L attribution from a trade
  blotter, plus liquidity-adjusted VaR using the order-book impact model already in the app.
- The trend portfolio trades spot prices as a proxy for perps. Next would be trading the perp series directly with funding as a
  cost/carry term, slippage from the order-book impact model, walk-forward parameter validation, and a carry signal blended with trend.
- Futures data comes from Binance's USD-M products only. A real futures desk would also need CME/ICE contracts, with roll schedules and
  back-adjusted continuous series.
- The blotter is a paper book computed on request. A production version would persist fills and lots, take real executions
  from a broker or exchange account, and reconcile them against exchange statements.
- Ops: alerting (email/Slack) on failed pipeline runs or stale data, authentication, and Alembic migrations once the schema evolves.

*Data: Binance public market data. Not investment advice.*
