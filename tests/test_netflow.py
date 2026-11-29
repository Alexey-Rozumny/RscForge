from __future__ import annotations

import asyncio
import ipaddress
import struct
import time
from dataclasses import replace
from datetime import datetime, timezone

from rscforge import db
from rscforge.stats import netflow
from rscforge.stats.repository import init_stats_db


def _addr(value: str) -> int:
    return int.from_bytes(ipaddress.IPv4Address(value).packed, "big")


def make_datagram(
    *,
    version: int = 5,
    src: str = "192.168.88.50",
    dst: str = "93.184.216.34",
    packets: int = 3,
    octets: int = 180,
    received_at: float | None = None,
) -> bytes:
    now = received_at or time.time()
    sys_uptime = 100000
    header = netflow.HEADER.pack(
        version,
        1,
        sys_uptime,
        int(now),
        0,
        1,
        0,
        0,
        0,
    )
    record = netflow.RECORD.pack(
        _addr(src),
        _addr(dst),
        _addr("192.168.88.1"),
        1,
        2,
        packets,
        octets,
        sys_uptime - 2000,
        sys_uptime - 1000,
        12345,
        443,
        0,
        0x02,
        6,
        0,
        0,
        0,
        0,
        0,
        0,
    )
    return header + record


def test_parse_v5_single_record() -> None:
    now = time.time()
    records = netflow.parse_v5(make_datagram(received_at=now), received_at=now)

    assert len(records) == 1
    record = records[0]
    assert record.src_ip == "192.168.88.50"
    assert record.dst_ip == "93.184.216.34"
    assert record.src_port == 12345
    assert record.dst_port == 443
    assert record.protocol == 6
    assert record.packets == 3
    assert record.octets == 180
    assert abs(datetime.fromisoformat(record.ended_at).timestamp() - (now - 1)) < 2


def test_parse_v5_rejects_wrong_version_and_truncation() -> None:
    import pytest

    with pytest.raises(netflow.NetFlowParseError, match="версия"):
        netflow.parse_v5(make_datagram(version=9))
    with pytest.raises(netflow.NetFlowParseError, match="обрезан"):
        netflow.parse_v5(make_datagram()[:-4])


def test_listener_stores_datagram_on_ephemeral_port(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setattr(
        db, "settings", replace(db.settings, db_path=tmp_path / "netflow.db")
    )
    monkeypatch.setattr(
        netflow.repository,
        "settings",
        replace(netflow.repository.settings, db_path=tmp_path / "netflow.db"),
    )
    monkeypatch.setattr(
        netflow,
        "settings",
        replace(
            netflow.settings,
            netflow_enabled=True,
            netflow_host="127.0.0.1",
            netflow_port=0,
            netflow_flush_seconds=0.05,
        ),
    )
    db.init_db()
    init_stats_db()

    async def scenario() -> dict:
        listener = netflow.NetFlowListener()
        assert await listener.start() is True
        assert listener.bound_port is not None
        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol,
            remote_addr=("127.0.0.1", listener.bound_port),
        )
        try:
            transport.sendto(make_datagram())
            for _ in range(40):
                await asyncio.sleep(0.05)
                if listener.status["records_stored"]:
                    break
        finally:
            transport.close()
            await listener.stop()
        return listener.status

    status = asyncio.run(scenario())
    assert status["records_stored"] >= 1
    assert status["datagrams_received"] >= 1
