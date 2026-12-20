from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query, Request

from ..config import settings
from ..stats import repository

router = APIRouter(prefix="/api/stats", tags=["stats"])


def _window(hours: int) -> dict[str, Any]:
    return repository._window(hours)


def _netflow_status(request: Request) -> dict[str, Any]:
    listener = getattr(request.app.state, "netflow_listener", None)
    if listener is not None:
        return listener.status
    return {
        "enabled": settings.netflow_enabled,
        "listening": False,
        "host": settings.netflow_host,
        "port": settings.netflow_port,
        "bound_port": None,
        "last_received_at": None,
        "last_error": None,
        "datagrams_received": 0,
        "datagrams_bad": 0,
        "datagrams_dropped": 0,
        "records_parsed": 0,
        "records_stored": 0,
    }


@router.get("/summary")
def summary(request: Request, hours: int = Query(24, ge=1, le=168)) -> dict[str, Any]:
    data = repository.dashboard(hours)["summary"]
    return {
        "window": _window(hours),
        **data,
        "netflow": _netflow_status(request),
        "dhcp": repository.get_dhcp_status(),
        "retention_minutes": settings.stats_retention_minutes,
    }


@router.get("/devices")
def devices(
    hours: int = Query(24, ge=1, le=168),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    return {
        "window": _window(hours),
        "items": repository.dashboard(hours)["devices"][:limit],
    }


@router.get("/lists")
def lists(
    hours: int = Query(24, ge=1, le=168),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    return {
        "window": _window(hours),
        "items": repository.dashboard(hours)["lists"][:limit],
    }


@router.get("/timeseries")
def timeseries(
    hours: int = Query(24, ge=1, le=168),
    bucket: Literal["minute", "hour"] = "hour",
) -> dict[str, Any]:
    return {
        "window": _window(hours),
        "bucket": bucket,
        "points": repository.dashboard(hours, bucket)["timeseries"],
    }
