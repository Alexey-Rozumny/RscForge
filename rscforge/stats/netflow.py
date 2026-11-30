from __future__ import annotations

import asyncio
import ipaddress
import logging
import struct
import time
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from ..config import settings
from ..repositories import utcnow
from . import repository

logger = logging.getLogger(__name__)

HEADER = struct.Struct("!HHIIIIBBH")
RECORD = struct.Struct("!IIIHHIIIIHHBBBBHHBBH")


class NetFlowParseError(ValueError):
    """Некорректный или неподдерживаемый datagram NetFlow."""


@dataclass(frozen=True)
class FlowRecord:
    src_ip: str
    dst_ip: str
    src_port: int
    dst_port: int
    protocol: int
    packets: int
    octets: int
    started_at: str
    ended_at: str
    observed_at: str
    tcp_flags: int
    exporter_ip: str


def _ipv4(value: int) -> str:
    return str(ipaddress.IPv4Address(struct.pack("!I", value)))


def _iso(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat(
        timespec="seconds"
    )


def _flow_time(
    unix_secs: int, sys_uptime: int, counter: int, received_at: float
) -> float:
    """Convert a NetFlow v5 uptime-relative counter to epoch seconds."""
    delta = (counter - sys_uptime) & 0xFFFFFFFF
    if delta > 0x7FFFFFFF:
        delta -= 0x100000000
    value = unix_secs + delta / 1000
    if abs(value - received_at) > 86400:
        return received_at
    return value


def parse_v5(data: bytes, received_at: float | None = None) -> list[FlowRecord]:
    """Parse one NetFlow v5 datagram into flow records."""
    if received_at is None:
        received_at = time.time()
    if len(data) < HEADER.size:
        raise NetFlowParseError("datagram короче заголовка NetFlow")

    (
        version,
        count,
        sys_uptime,
        unix_secs,
        _unix_nsecs,
        _sequence,
        _engine_type,
        _engine_id,
        _sampling,
    ) = HEADER.unpack_from(data)

    if version != 5:
        raise NetFlowParseError(f"неподдерживаемая версия NetFlow: {version}")
    if not 1 <= count <= 64:
        raise NetFlowParseError(f"некорректное число записей: {count}")
    expected = HEADER.size + count * RECORD.size
    if len(data) < expected:
        raise NetFlowParseError("datagram обрезан")

    observed_at = _iso(received_at)
    records: list[FlowRecord] = []
    for index in range(count):
        fields = RECORD.unpack_from(data, HEADER.size + index * RECORD.size)
        (
            src_addr,
            dst_addr,
            _next_hop,
            _input,
            _output,
            packets,
            octets,
            first,
            last,
            src_port,
            dst_port,
            _pad1,
            tcp_flags,
            protocol,
            _tos,
            _src_as,
            _dst_as,
            _src_mask,
            _dst_mask,
            _pad2,
        ) = fields
        records.append(
            FlowRecord(
                src_ip=_ipv4(src_addr),
                dst_ip=_ipv4(dst_addr),
                src_port=src_port,
                dst_port=dst_port,
                protocol=protocol,
                packets=packets,
                octets=octets,
                started_at=_iso(_flow_time(unix_secs, sys_uptime, first, received_at)),
                ended_at=_iso(_flow_time(unix_secs, sys_uptime, last, received_at)),
                observed_at=observed_at,
                tcp_flags=tcp_flags,
                exporter_ip="",
            )
        )
    return records


class NetFlowProtocol(asyncio.DatagramProtocol):
    def __init__(self, queue: asyncio.Queue, listener: "NetFlowListener") -> None:
        self.queue = queue
        self.listener = listener

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.listener._transport = transport

    def datagram_received(self, data: bytes, addr: Any) -> None:
        exporter = addr[0] if isinstance(addr, (tuple, list)) and addr else ""
        self.listener._counters["datagrams_received"] += 1
        self.listener._last_received_at = utcnow()
        try:
            self.queue.put_nowait((bytes(data), exporter))
        except asyncio.QueueFull:
            self.listener._counters["datagrams_dropped"] += 1

    def error_received(self, exc: Exception) -> None:
        logger.warning("NetFlow UDP error: %s", exc)
        self.listener._last_error = str(exc)


class NetFlowListener:
    """UDP-коллектор NetFlow v5 с пакетной записью в SQLite."""

    def __init__(
        self, sink: Callable[[Sequence[FlowRecord]], int] | None = None
    ) -> None:
        self._sink = sink or repository.store_flows
        self._queue: asyncio.Queue = asyncio.Queue(
            maxsize=settings.netflow_queue_size
        )
        self._transport: asyncio.BaseTransport | None = None
        self._worker: asyncio.Task | None = None
        self._stopping = False
        self._last_prune_at = 0.0
        self._last_received_at: str | None = None
        self._last_error: str | None = None
        self._counters = {
            "datagrams_received": 0,
            "datagrams_bad": 0,
            "datagrams_dropped": 0,
            "records_parsed": 0,
            "records_stored": 0,
        }

    async def start(self) -> bool:
        if not settings.netflow_enabled:
            logger.info("NetFlow-коллектор отключён")
            return False
        loop = asyncio.get_running_loop()
        try:
            transport, _protocol = await loop.create_datagram_endpoint(
                lambda: NetFlowProtocol(self._queue, self),
                local_addr=(settings.netflow_host, settings.netflow_port),
            )
        except OSError as exc:
            self._last_error = str(exc)
            logger.warning(
                "Не удалось слушать NetFlow на %s:%s: %s",
                settings.netflow_host,
                settings.netflow_port,
                exc,
            )
            return False
        self._transport = transport
        self._worker = asyncio.create_task(self._work(), name="rscforge-netflow")
        logger.info(
            "NetFlow v5 слушает UDP %s:%s",
            settings.netflow_host,
            self.bound_port,
        )
        return True

    async def stop(self) -> None:
        self._stopping = True
        if self._worker is not None:
            self._worker.cancel()
            with suppress(asyncio.CancelledError):
                await self._worker
            self._worker = None
        await self._drain()
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    @property
    def bound_port(self) -> int | None:
        if self._transport is None:
            return None
        sock = self._transport.get_extra_info("socket")
        if sock is None:
            return None
        return sock.getsockname()[1]

    @property
    def status(self) -> dict[str, Any]:
        return {
            "enabled": settings.netflow_enabled,
            "listening": self._transport is not None,
            "host": settings.netflow_host,
            "port": settings.netflow_port,
            "bound_port": self.bound_port,
            "last_received_at": self._last_received_at,
            "last_error": self._last_error,
            **self._counters,
        }

    async def _work(self) -> None:
        while not self._stopping:
            batch: list[tuple[bytes, str]] = []
            try:
                item = await asyncio.wait_for(
                    self._queue.get(), timeout=settings.netflow_flush_seconds
                )
            except asyncio.TimeoutError:
                item = None
            if item is not None:
                batch.append(item)
                while len(batch) < 256:
                    try:
                        batch.append(self._queue.get_nowait())
                    except asyncio.QueueEmpty:
                        break
            if batch:
                await self._flush(batch)

    async def _drain(self) -> None:
        batch: list[tuple[bytes, str]] = []
        while True:
            try:
                batch.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        if batch:
            await self._flush(batch)

    async def _flush(self, batch: Sequence[tuple[bytes, str]]) -> None:
        records: list[FlowRecord] = []
        now = time.time()
        for data, exporter in batch:
            try:
                parsed = parse_v5(data, received_at=now)
            except NetFlowParseError as exc:
                self._counters["datagrams_bad"] += 1
                logger.debug("Пропущен NetFlow datagram: %s", exc)
                continue
            for record in parsed:
                records.append(
                    FlowRecord(
                        **{**record.__dict__, "exporter_ip": exporter or record.exporter_ip}
                    )
                )
        self._counters["records_parsed"] += len(records)
        if not records:
            return
        try:
            stored = await asyncio.to_thread(self._sink, records)
            self._counters["records_stored"] += stored
            # Retention pruning is a write transaction; once a minute is plenty
            # and avoids extra lock churn on top of every NetFlow flush.
            now_mono = time.monotonic()
            if now_mono - self._last_prune_at >= 60:
                await asyncio.to_thread(repository.prune)
                self._last_prune_at = now_mono
        except Exception as exc:
            self._last_error = str(exc)
            logger.exception("Не удалось сохранить NetFlow-записи")
