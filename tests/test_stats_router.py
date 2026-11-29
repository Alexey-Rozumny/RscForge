from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient

from rscforge import db
from rscforge.routers import stats as stats_router
from rscforge.stats import repository
from rscforge.stats.netflow import FlowRecord
from rscforge.stats.repository import init_stats_db


def setup_app(tmp_path, monkeypatch) -> TestClient:
    path = tmp_path / "router.db"
    monkeypatch.setattr(db, "settings", replace(db.settings, db_path=path))
    monkeypatch.setattr(
        repository, "settings", replace(repository.settings, db_path=path)
    )
    db.init_db()
    init_stats_db()

    app = FastAPI()
    app.include_router(stats_router.router)
    return TestClient(app)


def test_summary_endpoint_shape(tmp_path, monkeypatch) -> None:
    client = setup_app(tmp_path, monkeypatch)
    response = client.get("/api/stats/summary")
    assert response.status_code == 200
    data = response.json()
    assert data["window"]["hours"] == 24
    assert data["flows"]["records"] == 0
    assert data["devices"]["known"] == 0
    assert data["netflow"]["listening"] is False
    assert isinstance(data["dhcp"]["configured"], bool)


def test_devices_lists_timeseries_endpoints(tmp_path, monkeypatch) -> None:
    client = setup_app(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    repository.store_flows(
        [
            FlowRecord(
                src_ip="192.168.88.50",
                dst_ip="203.0.113.10",
                src_port=1234,
                dst_port=443,
                protocol=6,
                packets=2,
                octets=200,
                started_at=now,
                ended_at=now,
                observed_at=now,
                tcp_flags=2,
                exporter_ip="192.168.88.1",
            )
        ]
    )
    repository.replace_reverse_map({"example.com": ["203.0.113.10"]})
    repository.upsert_devices(
        [{"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.88.50", "hostname": "laptop"}]
    )

    devices = client.get("/api/stats/devices").json()
    assert devices["items"][0]["hostname"] == "laptop"
    assert devices["items"][0]["top_domains"][0]["domain"] == "example.com"

    domains = client.get("/api/stats/lists").json()
    assert domains["items"][0]["domain"] == "example.com"

    points = client.get("/api/stats/timeseries?hours=2&bucket=hour").json()
    assert len(points["points"]) == 2
    assert points["points"][-1]["flows"] == 1


def test_stats_endpoints_reject_invalid_params(tmp_path, monkeypatch) -> None:
    client = setup_app(tmp_path, monkeypatch)
    assert client.get("/api/stats/summary?hours=0").status_code == 422
    assert client.get("/api/stats/timeseries?bucket=day").status_code == 422
