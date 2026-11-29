from __future__ import annotations

import asyncio
import ipaddress
import logging
from contextlib import suppress
from typing import Any

from ..config import settings
from . import repository

logger = logging.getLogger(__name__)


class DhcpPollingError(RuntimeError):
    """Опрос DHCP-аренд на MikroTik завершился ошибкой."""


async def fetch_leases() -> list[dict[str, Any]]:
    """Read bound DHCP leases from RouterOS through the classic API."""
    if not settings.mikrotik_enabled:
        raise DhcpPollingError("MikroTik API не настроен")

    try:
        from librouteros import async_connect
    except ImportError as exc:
        raise DhcpPollingError("Не установлена зависимость librouteros") from exc

    api: Any = None
    rows: list[dict[str, Any]] = []
    try:
        api = await async_connect(
            host=settings.mikrotik_host,
            port=settings.mikrotik_port,
            username=settings.mikrotik_username,
            password=settings.mikrotik_password,
            timeout=min(settings.mikrotik_timeout, 30),
        )
        async for row in api.path("/ip/dhcp-server/lease"):
            rows.append(dict(row))
    except Exception as exc:
        raise DhcpPollingError(str(exc)[:300]) from exc
    finally:
        if api is not None:
            with suppress(Exception):
                await api.close()

    devices: list[dict[str, Any]] = []
    for row in rows:
        if row.get("status") not in (None, "bound"):
            continue
        address = str(row.get("address") or "").strip()
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError:
            continue
        if not isinstance(parsed, ipaddress.IPv4Address):
            continue
        devices.append(
            {
                "ip": str(parsed),
                "mac": row.get("mac-address"),
                "hostname": row.get("host-name") or row.get("comment"),
            }
        )
    return devices


async def poll_devices_once() -> dict[str, Any]:
    """One safe polling iteration; never raises into the caller."""
    ok = False
    count = 0
    error: str | None = None
    try:
        leases = await fetch_leases()
        count = await asyncio.to_thread(repository.upsert_devices, leases)
        ok = True
    except Exception as exc:
        error = str(exc)[:300]
        logger.warning("Опрос DHCP-аренд MikroTik: %s", error)

    await asyncio.to_thread(
        repository.record_dhcp_poll, ok=ok, count=count, error=error
    )
    return {
        "ok": ok,
        "count": count,
        "error": error,
        "last_poll_at": repository.utcnow(),
    }


async def dhcp_poller_loop(stop_event: asyncio.Event) -> None:
    """Background DHCP poller with a configurable interval."""
    await asyncio.sleep(1)
    while not stop_event.is_set():
        await poll_devices_once()
        try:
            await asyncio.wait_for(
                stop_event.wait(), timeout=settings.dhcp_poll_minutes * 60
            )
        except asyncio.TimeoutError:
            pass
