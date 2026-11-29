from __future__ import annotations

from ..db import get_conn

STATS_SCHEMA = """
CREATE TABLE IF NOT EXISTS flow_stats (
    bucket_start TEXT NOT NULL,
    src_ip TEXT NOT NULL,
    dst_ip TEXT NOT NULL,
    src_port INTEGER NOT NULL,
    dst_port INTEGER NOT NULL,
    protocol INTEGER NOT NULL,
    packets INTEGER NOT NULL,
    octets INTEGER NOT NULL,
    flows INTEGER NOT NULL,
    PRIMARY KEY (bucket_start, src_ip, dst_ip, src_port, dst_port, protocol)
);
CREATE INDEX IF NOT EXISTS idx_flow_stats_bucket ON flow_stats(bucket_start);
CREATE INDEX IF NOT EXISTS idx_flow_stats_src ON flow_stats(src_ip, bucket_start);
CREATE INDEX IF NOT EXISTS idx_flow_stats_dst ON flow_stats(dst_ip, bucket_start);

CREATE TABLE IF NOT EXISTS device_stats (
    bucket_start TEXT NOT NULL,
    ip TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('src', 'dst')),
    packets INTEGER NOT NULL,
    octets INTEGER NOT NULL,
    flows INTEGER NOT NULL,
    PRIMARY KEY (bucket_start, ip, role)
);
CREATE INDEX IF NOT EXISTS idx_device_stats_bucket ON device_stats(bucket_start);
CREATE INDEX IF NOT EXISTS idx_device_stats_ip ON device_stats(ip, bucket_start);

CREATE TABLE IF NOT EXISTS devices (
    mac TEXT PRIMARY KEY,
    ip TEXT,
    hostname TEXT,
    last_seen_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'dhcp'
);
CREATE INDEX IF NOT EXISTS idx_devices_ip ON devices(ip);

CREATE TABLE IF NOT EXISTS ip_domain_map (
    ip TEXT NOT NULL,
    domain TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (ip, domain)
);
CREATE INDEX IF NOT EXISTS idx_ip_domain_map_domain ON ip_domain_map(domain);

CREATE TABLE IF NOT EXISTS dhcp_status (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_poll_at TEXT,
    last_error TEXT,
    leases INTEGER NOT NULL DEFAULT 0
);
INSERT OR IGNORE INTO dhcp_status(id) VALUES (1);
"""


def init_stats_db() -> None:
    """Create statistics tables without touching the application schema."""
    with get_conn() as conn:
        conn.executescript(STATS_SCHEMA)
