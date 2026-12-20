from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import time

from rscforge import db
from rscforge.stats import repository
from rscforge.stats.netflow import FlowRecord


def setup_db(tmp_path, monkeypatch, *, retention: int = 10080) -> None:
    path = tmp_path / "stats.db"
    monkeypatch.setattr(db, "settings", replace(db.settings, db_path=path))
    monkeypatch.setattr(
        repository,
        "settings",
        replace(repository.settings, db_path=path, stats_retention_minutes=retention),
    )
    db.init_db()
    repository.init_stats_db()


def record(
    *,
    src: str = "192.168.88.50",
    dst: str = "203.0.113.10",
    ended_at: str | None = None,
    packets: int = 1,
    octets: int = 100,
) -> FlowRecord:
    now = datetime.now(timezone.utc)
    return FlowRecord(
        src_ip=src,
        dst_ip=dst,
        src_port=12345,
        dst_port=443,
        protocol=6,
        packets=packets,
        octets=octets,
        started_at=(now - timedelta(seconds=1)).isoformat(timespec="seconds"),
        ended_at=ended_at or now.isoformat(timespec="seconds"),
        observed_at=now.isoformat(timespec="seconds"),
        tcp_flags=2,
        exporter_ip="192.168.88.1",
    )


def test_store_flows_upserts_minute_buckets(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    assert repository.store_flows([record(packets=2, octets=200), record(packets=3, octets=300)]) == 2

    with db.get_conn() as conn:
        row = conn.execute("SELECT packets, octets, flows FROM flow_stats").fetchone()
    assert dict(row) == {"packets": 5, "octets": 500, "flows": 2}

    assert repository.store_flows([record(packets=7, octets=700)]) == 1
    with db.get_conn() as conn:
        row = conn.execute("SELECT packets, octets, flows FROM flow_stats").fetchone()
    assert dict(row) == {"packets": 12, "octets": 1200, "flows": 3}


def test_prune_removes_old_buckets_only(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch, retention=60)
    now = datetime.now(timezone.utc)
    old = (now - timedelta(hours=2)).isoformat(timespec="seconds")
    recent = now.isoformat(timespec="seconds")
    repository.store_flows([record(dst="203.0.113.10", ended_at=old)])
    repository.store_flows([record(dst="203.0.113.11", ended_at=recent)])

    result = repository.prune()
    assert result["flow_rows"] == 1

    with db.get_conn() as conn:
        rows = conn.execute("SELECT dst_ip FROM flow_stats").fetchall()
    assert [row["dst_ip"] for row in rows] == ["203.0.113.11"]


def test_replace_reverse_map_replaces_stale_ips(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    first = repository.replace_reverse_map(
        {"example.com": ["203.0.113.10", "not-an-ip"]}
    )
    assert first["ips"] == 1
    assert first["domains"] == 1

    second = repository.replace_reverse_map({"other.example": ["203.0.113.11"]})
    assert second["ips"] == 1

    with db.get_conn() as conn:
        rows = conn.execute("SELECT ip, domain FROM ip_domain_map").fetchall()
    assert [(row["ip"], row["domain"]) for row in rows] == [
        ("203.0.113.11", "other.example")
    ]


def test_reverse_map_host_routes_use_exact_lookup(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    repository.replace_reverse_map(
        {},
        [
            {
                "normalized": "203.0.113.10/32",
                "kind": "cidr",
                "comment": "Host",
                "source_name": None,
            }
        ],
    )
    repository.store_flows([record(dst="203.0.113.10")])

    with db.get_conn() as conn:
        assert not repository._label_index(conn).has_networks
    data = repository.dashboard(24)
    assert data["summary"]["flows"]["hits"] == 1
    assert data["lists"][0]["domain"] == "Host"
    assert data["lists"][0]["ips"] == ["203.0.113.10/32"]


def test_reverse_map_matches_cidr_labels(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    repository.replace_reverse_map(
        {},
        [
            {
                "normalized": "203.0.113.0/24",
                "kind": "cidr",
                "comment": "Blocklist",
                "source_name": None,
            }
        ],
    )
    repository.store_flows([record(dst="203.0.113.10")])

    domains = repository.top_lists(24, 10)
    assert domains[0]["domain"] == "Blocklist"
    assert domains[0]["ips"] == ["203.0.113.0/24"]


def test_reverse_map_matches_overlapping_cidr_labels(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    repository.replace_reverse_map(
        {},
        [
            {
                "normalized": "203.0.113.0/24",
                "kind": "cidr",
                "comment": "wide",
                "source_name": None,
            },
            {
                "normalized": "203.0.113.128/25",
                "kind": "cidr",
                "comment": "narrow",
                "source_name": None,
            },
        ],
    )
    repository.store_flows([record(dst="203.0.113.200")])

    domains = repository.top_lists(24, 10)
    assert {item["domain"] for item in domains} == {"wide", "narrow"}


def test_upsert_devices_reassigns_ip_between_macs(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    assert repository.upsert_devices(
        [{"mac": "aa-bb-cc-dd-ee-ff", "ip": "192.168.88.50", "hostname": "old"}]
    ) == 1
    assert repository.upsert_devices(
        [{"mac": "AA:BB:CC:DD:EE:01", "ip": "192.168.88.50", "hostname": "new"}]
    ) == 1

    with db.get_conn() as conn:
        rows = conn.execute("SELECT mac, ip, hostname FROM devices ORDER BY mac").fetchall()
    assert [(row["ip"], row["hostname"]) for row in rows] == [
        ("192.168.88.50", "new"),
        (None, "old"),
    ]


def test_stats_query_shapes(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    repository.store_flows(
        [
            record(packets=5, octets=500),
            record(src="8.8.8.8", dst="1.1.1.1", packets=9, octets=900),
        ]
    )
    repository.replace_reverse_map({"example.com": ["203.0.113.10"]})
    repository.upsert_devices(
        [{"mac": "AA:BB:CC:DD:EE:FF", "ip": "192.168.88.50", "hostname": "laptop"}]
    )

    summary = repository.summary(24)
    assert summary["flows"]["hits"] == 1
    assert summary["flows"]["packets"] == 5
    assert summary["devices"]["known"] == 1
    assert summary["devices"]["active"] == 1
    assert summary["devices"]["active_ips"] == 1

    devices = repository.top_devices(24, 10)
    assert [item["ip"] for item in devices] == ["192.168.88.50"]
    assert devices[0]["hostname"] == "laptop"
    assert devices[0]["flows"] == 1
    assert devices[0]["packets"] == 5
    assert devices[0]["top_domains"][0]["domain"] == "example.com"

    domains = repository.top_lists(24, 10)
    assert domains[0]["domain"] == "example.com"
    assert domains[0]["ips"] == ["203.0.113.10"]

    points = repository.timeseries(24, "hour")
    assert len(points) == 24
    assert points[-1]["flows"] == 1


def test_dashboard_shares_one_calculation(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    repository.store_flows([record()])
    repository.replace_reverse_map({"example.com": ["203.0.113.10"]})

    data = repository.dashboard(24)
    assert data["summary"] == repository.summary(24)
    assert data["devices"] == repository.top_devices(24, 100)
    assert data["lists"] == repository.top_lists(24, 100)
    assert data["timeseries"] == repository.timeseries(24, "hour")
    assert repository.top_devices(24, 1) == data["devices"][:1]


def test_dashboard_is_invalidated_when_map_changes(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    repository.store_flows([record()])

    assert repository.summary(24)["flows"]["hits"] == 0
    repository.replace_reverse_map({"example.com": ["203.0.113.10"]})
    assert repository.summary(24)["flows"]["hits"] == 1


def test_dashboard_builds_once_for_concurrent_requests(tmp_path, monkeypatch) -> None:
    setup_db(tmp_path, monkeypatch)
    repository.store_flows([record()])
    repository.replace_reverse_map({"example.com": ["203.0.113.10"]})

    calls = []
    original = repository._build_dashboard

    def counted(hours: int, bucket: str):
        calls.append((hours, bucket))
        time.sleep(0.05)
        return original(hours, bucket)

    monkeypatch.setattr(repository, "_build_dashboard", counted)
    repository.invalidate_stats_cache()

    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [
            pool.submit(repository.summary, 24),
            pool.submit(repository.top_devices, 24, 20),
            pool.submit(repository.top_lists, 24, 20),
            pool.submit(repository.timeseries, 24, "hour"),
        ]
        for future in futures:
            future.result()

    assert calls == [(24, "hour")]
