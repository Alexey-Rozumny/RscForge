from __future__ import annotations

import asyncio
import sys
import types
from dataclasses import replace

from rscforge import db
from rscforge.stats import dhcp, repository
from rscforge.stats.repository import init_stats_db


class FakeLeases:
    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    def __aiter__(self):
        async def iterate():
            for row in self.rows:
                yield row

        return iterate()


class FakeApi:
    def __init__(self, rows: list[dict]) -> None:
        self.leases = FakeLeases(rows)
        self.closed = False

    def path(self, path: str) -> FakeLeases:
        assert path == "/ip/dhcp-server/lease"
        return self.leases

    async def close(self) -> None:
        self.closed = True


def setup_db(tmp_path, monkeypatch) -> None:
    path = tmp_path / "dhcp.db"
    monkeypatch.setattr(db, "settings", replace(db.settings, db_path=path))
    monkeypatch.setattr(
        repository, "settings", replace(repository.settings, db_path=path)
    )
    db.init_db()
    init_stats_db()


def setup_api(monkeypatch, *, rows=None, connect_error=None) -> FakeApi:
    api = FakeApi(rows or [])

    async def fake_connect(**kwargs):
        if connect_error is not None:
            raise connect_error
        return api

    monkeypatch.setitem(
        sys.modules, "librouteros", types.SimpleNamespace(async_connect=fake_connect)
    )
    monkeypatch.setattr(
        dhcp,
        "settings",
        replace(
            dhcp.settings,
            mikrotik_host="192.0.2.1",
            mikrotik_username="api",
            mikrotik_password="secret",
            mikrotik_script="rscforge-update",
        ),
    )
    return api


ROWS = [
    {
        "address": "192.168.88.50",
        "mac-address": "aa:bb:cc:dd:ee:ff",
        "host-name": "laptop",
        "status": "bound",
    },
    {
        "address": "192.168.88.51",
        "mac-address": "AA:BB:CC:DD:EE:01",
        "host-name": "",
        "status": "waiting",
    },
    {
        "address": "not-an-ip",
        "mac-address": "AA:BB:CC:DD:EE:02",
        "host-name": "bad",
        "status": "bound",
    },
]


def test_fetch_leases_normalizes_bound_leases(monkeypatch) -> None:
    setup_api(monkeypatch, rows=ROWS)
    leases = asyncio.run(dhcp.fetch_leases())

    assert leases == [
        {"ip": "192.168.88.50", "mac": "aa:bb:cc:dd:ee:ff", "hostname": "laptop"}
    ]


def test_poll_devices_once_upserts_and_records_status(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    api = setup_api(monkeypatch, rows=ROWS)

    result = asyncio.run(dhcp.poll_devices_once())
    assert result["ok"] is True
    assert result["count"] == 1
    assert api.closed is True

    status = repository.get_dhcp_status()
    assert status["leases"] == 1
    assert status["last_error"] is None
    assert status["last_poll_at"] is not None

    with db.get_conn() as conn:
        row = conn.execute("SELECT mac, hostname FROM devices").fetchone()
    assert dict(row) == {"mac": "AA:BB:CC:DD:EE:FF", "hostname": "laptop"}


def test_poll_devices_once_handles_connection_error(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    setup_api(monkeypatch, connect_error=OSError("connection refused"))

    result = asyncio.run(dhcp.poll_devices_once())
    assert result["ok"] is False
    assert "connection refused" in result["error"]

    status = repository.get_dhcp_status()
    assert status["last_error"] is not None


def test_poll_devices_once_skips_when_mikrotik_not_configured(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    setup_api(monkeypatch)

    def unexpected_connect(**kwargs):
        raise AssertionError("API should not be called")

    monkeypatch.setitem(
        sys.modules,
        "librouteros",
        types.SimpleNamespace(async_connect=unexpected_connect),
    )
    monkeypatch.setattr(
        dhcp, "settings", replace(dhcp.settings, mikrotik_host="")
    )

    result = asyncio.run(dhcp.poll_devices_once())
    assert result["ok"] is False
    assert "не настроен" in result["error"]
