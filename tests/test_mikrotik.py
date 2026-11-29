from __future__ import annotations

import asyncio
import sys
import types
from dataclasses import replace

import pytest

from rscforge import mikrotik


class FakeScripts:
    def __init__(self, rows: list[dict], run_error: Exception | None = None) -> None:
        self.rows = rows
        self.run_error = run_error
        self.run_calls: list[tuple[str, dict]] = []

    def __aiter__(self):
        async def iterate():
            for row in self.rows:
                yield row

        return iterate()

    async def __call__(self, command: str, **kwargs):
        self.run_calls.append((command, kwargs))
        if self.run_error is not None:
            raise self.run_error
        if False:  # make this an async generator, like librouteros.AsyncPath
            yield {}


class FakeApi:
    def __init__(self, scripts: FakeScripts) -> None:
        self.scripts = scripts
        self.closed = False

    def path(self, path: str) -> FakeScripts:
        assert path == "/system/script"
        return self.scripts

    async def close(self) -> None:
        self.closed = True


def setup_fake(
    monkeypatch,
    *,
    rows: list[dict],
    connect_error: Exception | None = None,
    run_error: Exception | None = None,
):
    scripts = FakeScripts(rows, run_error=run_error)
    api = FakeApi(scripts)
    calls: list[dict] = []

    async def fake_connect(**kwargs):
        calls.append(kwargs)
        if connect_error is not None:
            raise connect_error
        return api

    monkeypatch.setitem(
        sys.modules, "librouteros", types.SimpleNamespace(async_connect=fake_connect)
    )
    monkeypatch.setattr(
        mikrotik,
        "settings",
        replace(
            mikrotik.settings,
            mikrotik_host="192.0.2.1",
            mikrotik_port=8728,
            mikrotik_username="api",
            mikrotik_password="secret",
            mikrotik_script="rscforge-update",
        ),
    )
    return scripts, api, calls


def test_run_update_script_runs_script_by_name(monkeypatch) -> None:
    scripts, api, calls = setup_fake(
        monkeypatch,
        rows=[
            {".id": "*1", "name": "other"},
            {".id": "*3", "name": "rscforge-update"},
        ],
    )

    result = asyncio.run(mikrotik.run_update_script())

    assert result == {
        "ok": True,
        "host": "192.0.2.1",
        "script": "rscforge-update",
    }
    assert calls == [
        {
            "host": "192.0.2.1",
            "port": 8728,
            "username": "api",
            "password": "secret",
            "timeout": mikrotik.settings.mikrotik_timeout,
        }
    ]
    assert scripts.run_calls == [("run", {".id": "*3"})]
    assert api.closed is True


def test_missing_script_raises_and_closes_connection(monkeypatch) -> None:
    _, api, _ = setup_fake(monkeypatch, rows=[{".id": "*1", "name": "other"}])

    with pytest.raises(mikrotik.MikroTikError, match="не найден"):
        asyncio.run(mikrotik.run_update_script())

    assert api.closed is True


def test_not_configured_does_not_connect(monkeypatch) -> None:
    _, _, calls = setup_fake(monkeypatch, rows=[])
    monkeypatch.setattr(
        mikrotik, "settings", replace(mikrotik.settings, mikrotik_host="")
    )

    with pytest.raises(mikrotik.MikroTikNotConfigured):
        asyncio.run(mikrotik.run_update_script())

    assert calls == []


def test_connection_error_is_wrapped(monkeypatch) -> None:
    setup_fake(
        monkeypatch,
        rows=[],
        connect_error=OSError("connection refused"),
    )

    with pytest.raises(mikrotik.MikroTikError, match="connection refused"):
        asyncio.run(mikrotik.run_update_script())


def test_timeout_error_is_explained(monkeypatch) -> None:
    _, api, _ = setup_fake(
        monkeypatch,
        rows=[{".id": "*1", "name": "rscforge-update"}],
        run_error=asyncio.TimeoutError(),
    )

    with pytest.raises(mikrotik.MikroTikError, match="Таймаут MikroTik API"):
        asyncio.run(mikrotik.run_update_script())

    assert api.closed is True


def test_status_does_not_expose_password(monkeypatch) -> None:
    setup_fake(monkeypatch, rows=[])

    status = mikrotik.status()

    assert status["configured"] is True
    assert status["host"] == "192.0.2.1"
    assert status["script"] == "rscforge-update"
    assert "secret" not in str(status)
