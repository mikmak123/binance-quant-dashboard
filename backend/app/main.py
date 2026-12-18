from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy import text

from . import db, ingest, ticks
from .binance import BinanceError, Unreachable, gateway
from .config import settings
from .futures import futures
from .routers import analysis, futures as futures_router, market, quality, trading
from .stream import hub

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Postgres may still be starting even after compose's healthcheck in rare cases: retry.
    for attempt in range(30):
        try:
            db.init_db()
            break
        except Exception as exc:
            log.warning("database not ready (%s), retry %s/30", type(exc).__name__, attempt + 1)
            await asyncio.sleep(2)
    await gateway.start()
    log.info("data source: %s", gateway.status())
    await futures.probe(force=True)
    log.info("futures source: %s", futures.status())
    stop = asyncio.Event()
    loops: list[asyncio.Task] = []
    if os.getenv("DISABLE_SCHEDULER") != "1":
        loops.append(asyncio.create_task(ingest.scheduler_loop(stop)))   # bars + reference data
        loops.append(asyncio.create_task(ticks.tick_loop(stop)))         # tick data, faster cadence
    yield
    stop.set()
    await hub.shutdown()
    for task in loops:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    await gateway.close()


app = FastAPI(
    title="Crypto Quant Dashboard API",
    version="1.0.0",
    description="Market, risk, backtesting, microstructure and data-quality analytics on Binance public data.",
    lifespan=lifespan,
    docs_url="/api/docs",
    redoc_url=None,
    openapi_url="/api/openapi.json",
)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
app.include_router(market.router)
app.include_router(analysis.router)
app.include_router(quality.router)
app.include_router(futures_router.router)
app.include_router(trading.router)


@app.exception_handler(BinanceError)
async def _binance_error(_: Request, exc: BinanceError):
    return JSONResponse(status_code=400 if exc.status < 500 else 502,
                        content={"detail": f"Binance: {exc.message}"})


@app.exception_handler(Unreachable)
async def _unreachable(_: Request, exc: Unreachable):
    return JSONResponse(status_code=503, content={"detail": f"Binance unreachable: {exc}"})


@app.get("/api/health", tags=["system"])
def health():
    try:
        with db.engine().connect() as conn:
            conn.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    return {"status": "ok" if db_ok else "degraded", "database": db_ok, "data": gateway.status()}


@app.get("/api/system/status", tags=["system"])
def system_status():
    return {**gateway.status(), "universe": settings.universe, "benchmark": settings.benchmark,
            "ingest_interval_seconds": settings.ingest_interval_seconds}


class _SPAStaticFiles(StaticFiles):
    """Serve the built Angular app; unknown paths fall back to index.html (client-side routes)."""

    async def get_response(self, path, scope):
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as exc:
            if exc.status_code == 404 and not path.startswith(("api", "ws")):
                return await super().get_response("index.html", scope)
            raise


@app.websocket("/ws/market/{symbol}")
async def market_stream(ws: WebSocket, symbol: str):
    await ws.accept()
    feed = await hub.subscribe(symbol.upper(), ws)
    try:
        while True:
            await ws.receive_text()  # we don't expect client messages; this detects disconnects
    except WebSocketDisconnect:
        pass
    finally:
        await hub.unsubscribe(feed, ws)


# No-Docker mode: when STATIC_DIR points at a built frontend, the API serves the UI too
# (in Docker, nginx serves the UI instead). Mounted last so /api and /ws take precedence.
_static = os.getenv("STATIC_DIR")
if _static and os.path.isdir(_static):
    app.mount("/", _SPAStaticFiles(directory=_static, html=True), name="ui")
