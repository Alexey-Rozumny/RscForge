from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor

from .config import settings

logger = logging.getLogger(__name__)


class TemporaryDnsError(RuntimeError):
    """Resolver is temporarily unavailable (not an authoritative NXDOMAIN)."""


# domain -> (expires_at_monotonic, ipv4 addresses)
_cache: dict[str, tuple[float, tuple[str, ...]]] = {}

# DNS lookups run in a dedicated pool: a stuck system resolver must never
# consume the event loop's default executor, which also serves sync FastAPI
# endpoints and other ``asyncio.to_thread`` calls.
_executor_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None


def _get_executor() -> ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            workers = max(8, settings.dns_concurrency)
            _executor = ThreadPoolExecutor(
                max_workers=workers, thread_name_prefix="rscforge-dns"
            )
        return _executor


def _lookup(domain: str) -> tuple[str, ...]:
    try:
        infos = socket.getaddrinfo(
            domain, None, family=socket.AF_INET, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        if exc.errno in {socket.EAI_AGAIN, socket.EAI_FAIL}:
            raise TemporaryDnsError(str(exc)) from exc
        return ()
    except OSError as exc:
        raise TemporaryDnsError(str(exc)) from exc

    addresses: list[str] = []
    seen: set[str] = set()
    for info in infos:
        address = info[4][0]
        if address not in seen:
            seen.add(address)
            addresses.append(address)
    return tuple(addresses)


def _stale(domain: str) -> tuple[str, ...]:
    cached = _cache.get(domain)
    if cached is not None and cached[1]:
        return cached[1]
    return ()


async def resolve_domain(
    domain: str, semaphore: asyncio.Semaphore | None = None
) -> tuple[str, ...]:
    now = time.monotonic()
    cached = _cache.get(domain)
    if cached is not None and cached[0] > now:
        return cached[1]

    limit = semaphore or asyncio.Semaphore(settings.dns_concurrency)
    loop = asyncio.get_running_loop()
    executor = _get_executor()
    try:
        async with limit:
            addresses = await asyncio.wait_for(
                loop.run_in_executor(executor, _lookup, domain),
                timeout=settings.dns_timeout,
            )
    except (TemporaryDnsError, asyncio.TimeoutError) as exc:
        reason = str(exc) or "таймаут"
        if cached is not None and cached[1]:
            logger.warning(
                "DNS %s: %s — использую устаревший кэш (%s адресов)",
                domain,
                reason,
                len(cached[1]),
            )
            return cached[1]
        # Temporary failure must not be cached as an empty result: otherwise
        # one DNS outage hides the domain for the whole cache TTL.
        logger.warning("DNS %s: %s — повторю при следующем экспорте", domain, reason)
        return ()

    _cache[domain] = (time.monotonic() + settings.dns_cache_ttl, addresses)
    return addresses


async def resolve_domains(domains: Iterable[str]) -> dict[str, list[str]]:
    """Resolve unique domains to IPv4 addresses in parallel.

    The whole batch has a bounded deadline so an unavailable resolver cannot
    hold the export endpoint (and the rest of the UI) open indefinitely.
    """
    unique = sorted({domain for domain in domains if domain})
    if not unique:
        return {}
    semaphore = asyncio.Semaphore(settings.dns_concurrency)
    tasks = {
        asyncio.create_task(resolve_domain(domain, semaphore)): domain
        for domain in unique
    }
    timeout = settings.dns_total_timeout
    done, pending = await asyncio.wait(
        tasks, timeout=timeout if timeout and timeout > 0 else None
    )
    if pending:
        logger.warning(
            "DNS: не успел разрешить %s доменов за %.1f с — продолжаю с тем, что есть",
            len(pending),
            timeout,
        )
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    results: dict[str, list[str]] = {}
    for task, domain in tasks.items():
        if task in done and not task.cancelled():
            try:
                results[domain] = list(task.result())
            except Exception as exc:
                logger.warning("DNS %s: ошибка разрешения: %s", domain, exc)
                results[domain] = list(_stale(domain))
        else:
            results[domain] = list(_stale(domain))
    return results
