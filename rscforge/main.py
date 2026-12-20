from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from . import __version__
from .auth import auth_middleware
from .db import init_db
from .routers import entries, export, mikrotik, pages, sources
from .routers import settings as settings_router
from .routers import stats as stats_router
from .scheduler import scheduler_loop
from .stats import dhcp as stats_dhcp
from .stats import netflow as stats_netflow
from .stats.repository import init_stats_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    init_stats_db()
    stop_event = asyncio.Event()
    scheduler_task = asyncio.create_task(
        scheduler_loop(stop_event), name="rscforge-scheduler"
    )
    netflow_listener = stats_netflow.NetFlowListener()
    await netflow_listener.start()
    dhcp_task = asyncio.create_task(
        stats_dhcp.dhcp_poller_loop(stop_event), name="rscforge-dhcp-poller"
    )
    app.state.stop_event = stop_event
    app.state.scheduler_task = scheduler_task
    app.state.netflow_listener = netflow_listener
    app.state.dhcp_task = dhcp_task
    logger.info("RscForge %s started", __version__)
    try:
        yield
    finally:
        stop_event.set()
        scheduler_task.cancel()
        with suppress(asyncio.CancelledError):
            await scheduler_task
        dhcp_task.cancel()
        with suppress(asyncio.CancelledError):
            await dhcp_task
        await netflow_listener.stop()


app = FastAPI(title="RscForge", version=__version__, lifespan=lifespan)
app.middleware("http")(auth_middleware)


@app.middleware("http")
async def static_no_cache(request, call_next):
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response

app.include_router(pages.router)
app.include_router(sources.router)
app.include_router(entries.router)
app.include_router(export.router)
app.include_router(mikrotik.router)
app.include_router(settings_router.router)
app.include_router(stats_router.router)

app.mount(
    "/static",
    StaticFiles(directory=Path(__file__).resolve().parent / "static"),
    name="static",
)
