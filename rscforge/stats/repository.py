from __future__ import annotations

import ipaddress
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence

from ..config import settings
from ..db import get_conn
from ..repositories import utcnow
from .schema import init_stats_db  # noqa: F401  (re-export for main.py)

if TYPE_CHECKING:
    from .netflow import FlowRecord


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _window(hours: int) -> dict[str, Any]:
    to_dt = _now()
    return {
        "hours": hours,
        "from": _iso(to_dt - timedelta(hours=hours)),
        "to": _iso(to_dt),
    }


def _cutoff(hours: int | None = None) -> str:
    if hours is None:
        delta = timedelta(minutes=settings.stats_retention_minutes)
    else:
        delta = timedelta(hours=hours)
    return _iso(_now() - delta)


def _bucket(value: str | None) -> str:
    if value:
        try:
            parsed = datetime.fromisoformat(value)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return _iso(parsed.replace(second=0, microsecond=0))
        except ValueError:
            pass
    return _iso(_now().replace(second=0, microsecond=0))


_LOCAL_IPV4 = tuple(
    ipaddress.ip_network(value)
    for value in (
        "10.0.0.0/8",
        "172.16.0.0/12",
        "192.168.0.0/16",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
    )
)


def _is_local_ip(ip: str, known_ips: set[str]) -> bool:
    """Only LAN-local addresses are shown as devices.

    NetFlow also contains public peers. ``ipaddress.is_private`` is too broad
    here: it also classifies TEST-NET documentation ranges as private, so the
    usual RFC1918 networks are listed explicitly. DHCP leases always win.
    """
    if ip in known_ips:
        return True
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if address.version == 6:
        return address.is_loopback or address.is_link_local or address.is_private
    return any(address in network for network in _LOCAL_IPV4)


def store_flows(records: Sequence["FlowRecord"]) -> int:
    """Aggregate flow records into minute buckets and upsert them."""
    if not records:
        return 0

    flows: dict[tuple, list[int]] = defaultdict(lambda: [0, 0, 0])
    devices: dict[tuple, list[int]] = defaultdict(lambda: [0, 0, 0])

    for record in records:
        bucket = _bucket(record.ended_at)
        flow_key = (
            bucket,
            record.src_ip,
            record.dst_ip,
            record.src_port,
            record.dst_port,
            record.protocol,
        )
        totals = flows[flow_key]
        totals[0] += record.packets
        totals[1] += record.octets
        totals[2] += 1

        for ip in {record.src_ip, record.dst_ip}:
            if not ip:
                continue
            for role in ("src", "dst"):
                # Каждый IP учитывается в своей роли, даже если он один и тот же.
                peer = record.src_ip if role == "src" else record.dst_ip
                if peer != ip:
                    continue
                device_key = (bucket, ip, role)
                device_totals = devices[device_key]
                device_totals[0] += record.packets
                device_totals[1] += record.octets
                device_totals[2] += 1

    with get_conn() as conn:
        conn.executemany(
            """
            INSERT INTO flow_stats
                (bucket_start, src_ip, dst_ip, src_port, dst_port, protocol,
                 packets, octets, flows)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(bucket_start, src_ip, dst_ip, src_port, dst_port, protocol)
            DO UPDATE SET
                packets = flow_stats.packets + excluded.packets,
                octets = flow_stats.octets + excluded.octets,
                flows = flow_stats.flows + excluded.flows
            """,
            [key + tuple(values) for key, values in flows.items()],
        )
        conn.executemany(
            """
            INSERT INTO device_stats
                (bucket_start, ip, role, packets, octets, flows)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(bucket_start, ip, role)
            DO UPDATE SET
                packets = device_stats.packets + excluded.packets,
                octets = device_stats.octets + excluded.octets,
                flows = device_stats.flows + excluded.flows
            """,
            [key + tuple(values) for key, values in devices.items()],
        )
    return len(records)


def prune(hours: int | None = None) -> dict[str, Any]:
    cutoff = _cutoff(hours)
    with get_conn() as conn:
        flow_rows = conn.execute(
            "DELETE FROM flow_stats WHERE bucket_start < ?", (cutoff,)
        ).rowcount
        device_rows = conn.execute(
            "DELETE FROM device_stats WHERE bucket_start < ?", (cutoff,)
        ).rowcount
    return {"flow_rows": flow_rows, "device_rows": device_rows, "cutoff": cutoff}


def replace_reverse_map(
    resolved: Mapping[str, Sequence[str]],
    entries: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Persist the address -> label map built during .rsc export.

    Labels for resolved domains are domain names; labels for literal IP/CIDR
    entries are their comments or source names. CIDR prefixes are matched by
    the dashboard with an IP membership check.
    """
    inverted: dict[str, set[str]] = defaultdict(set)
    for domain, addresses in resolved.items():
        label = (domain or "").strip().lower()
        if not label:
            continue
        for address in addresses or []:
            try:
                ip = str(ipaddress.ip_address(str(address).strip()))
            except ValueError:
                continue
            inverted[ip].add(label)

    for entry in entries or []:
        if entry.get("kind") not in {"ip", "cidr"}:
            continue
        value = str(entry.get("normalized") or "").strip()
        try:
            address = str(ipaddress.ip_network(value, strict=False))
        except ValueError:
            continue
        comment = " ".join(str(entry.get("comment") or "").split())[:100]
        if not comment:
            source = str(entry.get("source_name") or "").strip()
            comment = f"src={source}" if source else "manual"
        inverted[address].add(comment)

    updated_at = utcnow()
    rows = [
        (address, label, updated_at)
        for address, labels in inverted.items()
        for label in sorted(labels)
    ]
    with get_conn() as conn:
        conn.execute("DELETE FROM ip_domain_map")
        if rows:
            conn.executemany(
                """
                INSERT INTO ip_domain_map(ip, domain, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(ip, domain) DO UPDATE SET updated_at = excluded.updated_at
                """,
                rows,
            )
    labels = {label for values in inverted.values() for label in values}
    return {
        "ips": len(inverted),
        "labels": len(labels),
        "domains": len(labels),  # backward-compatible alias
        "updated_at": updated_at,
    }


class _LabelIndex:
    """Exact-IP map plus a binary prefix trie for CIDR labels."""

    __slots__ = ("exact", "tries")

    def __init__(
        self,
        exact: dict[str, set[str]],
        networks: Sequence[tuple[Any, str]],
    ) -> None:
        self.exact = exact
        self.tries: dict[int, dict[Any, Any]] = {4: {}, 6: {}}
        for network, label in networks:
            node = self.tries[network.version]
            value = int(network.network_address)
            for shift in range(network.max_prefixlen - 1, -1, -1):
                if shift < network.max_prefixlen - network.prefixlen:
                    break
                node = node.setdefault((value >> shift) & 1, {})
            node.setdefault("labels", set()).add(label)

    def labels_for(self, ip: str) -> set[str]:
        labels = set(self.exact.get(ip, set()))
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return labels
        node = self.tries[address.version]
        value = int(address)
        for shift in range(address.max_prefixlen - 1, -1, -1):
            node = node.get((value >> shift) & 1)
            if node is None:
                break
            labels.update(node.get("labels", ()))
        return labels


def _label_index(conn: Any) -> _LabelIndex:
    exact: dict[str, set[str]] = defaultdict(set)
    networks: list[tuple[Any, str]] = []
    for row in conn.execute("SELECT ip, domain FROM ip_domain_map").fetchall():
        address, label = row["ip"], row["domain"]
        try:
            if "/" in address:
                networks.append((ipaddress.ip_network(address, strict=False), label))
            else:
                exact[address].add(label)
        except ValueError:
            continue
    return _LabelIndex(exact, networks)


def _label_lookup(index: _LabelIndex) -> Callable[[str], set[str]]:
    """Cache label matching per request.

    A 24-hour window contains many rows for the same few IPs. Without this
    cache every row scans the full CIDR list again, which is slow for large
    address-lists.
    """
    cache: dict[str, set[str]] = {}

    def lookup(ip: str) -> set[str]:
        labels = cache.get(ip)
        if labels is None:
            labels = index.labels_for(ip)
            cache[ip] = labels
        return labels

    return lookup


def _normalize_mac(value: str | None) -> str | None:
    if not value:
        return None
    mac = value.strip().replace("-", ":").upper()
    parts = mac.split(":")
    if len(parts) != 6 or any(len(part) != 2 for part in parts):
        return None
    if any(any(character not in "0123456789ABCDEF" for character in part) for part in parts):
        return None
    return mac


def upsert_devices(rows: Sequence[Mapping[str, Any]]) -> int:
    """Sync DHCP leases into the device directory."""
    prepared: list[tuple[str, str | None, str | None, str]] = []
    seen: set[str] = set()
    for row in rows:
        mac = _normalize_mac(str(row.get("mac") or row.get("mac-address") or ""))
        if not mac or mac in seen:
            continue
        seen.add(mac)
        ip = str(row.get("ip") or row.get("address") or "").strip() or None
        hostname = str(row.get("hostname") or row.get("host-name") or "").strip() or None
        prepared.append((mac, ip, hostname, utcnow()))

    with get_conn() as conn:
        for mac, ip, hostname, last_seen in prepared:
            if ip:
                conn.execute(
                    "UPDATE devices SET ip = NULL WHERE ip = ? AND mac <> ?", (ip, mac)
                )
            conn.execute(
                """
                INSERT INTO devices(mac, ip, hostname, last_seen_at, source)
                VALUES (?, ?, ?, ?, 'dhcp')
                ON CONFLICT(mac) DO UPDATE SET
                    ip = excluded.ip,
                    hostname = excluded.hostname,
                    last_seen_at = excluded.last_seen_at,
                    source = 'dhcp'
                """,
                (mac, ip, hostname, last_seen),
            )
    return len(prepared)


def record_dhcp_poll(
    *, ok: bool, count: int = 0, error: str | None = None
) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            UPDATE dhcp_status
               SET last_poll_at = ?, last_error = ?, leases = ?
             WHERE id = 1
            """,
            (utcnow(), None if ok else (error or "неизвестная ошибка"), count),
        )


def get_dhcp_status() -> dict[str, Any]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT last_poll_at, last_error, leases FROM dhcp_status WHERE id = 1"
        ).fetchone()
    data = dict(row) if row else {"last_poll_at": None, "last_error": None, "leases": 0}
    data.update(
        {
            "configured": settings.mikrotik_enabled,
            "host": settings.mikrotik_host or None,
            "poll_minutes": settings.dhcp_poll_minutes,
        }
    )
    return data


def summary(hours: int) -> dict[str, Any]:
    cutoff = _window(hours)["from"]
    with get_conn() as conn:
        flow_rows = conn.execute(
            """
            SELECT src_ip, dst_ip, flows, packets, octets
              FROM flow_stats
             WHERE bucket_start >= ?
            """,
            (cutoff,),
        ).fetchall()
        known_ips = {
            row["ip"]
            for row in conn.execute("SELECT ip FROM devices WHERE ip IS NOT NULL")
        }
        lookup = _label_lookup(_label_index(conn))

    records = 0
    hits = 0
    packets = 0
    octets = 0
    src_ips: set[str] = set()
    dst_ips: set[str] = set()
    local_ips: set[str] = set()
    for row in flow_rows:
        src_labels = lookup(row["src_ip"])
        dst_labels = lookup(row["dst_ip"])
        if not src_labels and not dst_labels:
            continue
        records += 1
        hits += row["flows"]
        packets += row["packets"]
        octets += row["octets"]
        src_ips.add(row["src_ip"])
        dst_ips.add(row["dst_ip"])
        for ip in (row["src_ip"], row["dst_ip"]):
            if _is_local_ip(ip, known_ips):
                local_ips.add(ip)

    known = len(known_ips)
    active_ips = len(local_ips)
    active = len(local_ips & known_ips)
    return {
        "flows": {
            "records": records,
            "hits": hits,
            "packets": packets,
            "octets": octets,
            "unique_src_ips": len(src_ips),
            "unique_dst_ips": len(dst_ips),
        },
        "devices": {"known": known, "active": active, "active_ips": active_ips},
    }


def _device_identity(conn: Any, ip: str) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT mac, hostname
          FROM devices
         WHERE ip = ?
         ORDER BY last_seen_at DESC
         LIMIT 1
        """,
        (ip,),
    ).fetchone()
    if not row:
        return {"mac": None, "hostname": None}
    return {"mac": row["mac"], "hostname": row["hostname"]}


def _label_totals(
    rows: Sequence[Mapping[str, Any]], lookup: Callable[[str], set[str]]
) -> list[dict[str, Any]]:
    totals: dict[str, dict[str, Any]] = {}
    for row in rows:
        labels: set[str] = set()
        for endpoint in (row["src_ip"], row["dst_ip"]):
            labels.update(lookup(endpoint))
        for label in labels:
            item = totals.setdefault(
                label,
                {
                    "domain": label,
                    "flows": 0,
                    "packets": 0,
                    "octets": 0,
                    "last_seen_at": row["bucket_start"],
                },
            )
            item["flows"] += row["flows"]
            item["packets"] += row["packets"]
            item["octets"] += row["octets"]
            item["last_seen_at"] = max(item["last_seen_at"], row["bucket_start"])
    return sorted(
        totals.values(), key=lambda item: (item["octets"], item["flows"]), reverse=True
    )


def top_devices(hours: int, limit: int) -> list[dict[str, Any]]:
    cutoff = _window(hours)["from"]
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT src_ip, dst_ip, flows, packets, octets, bucket_start
              FROM flow_stats
             WHERE bucket_start >= ?
            """,
            (cutoff,),
        ).fetchall()
        known_ips = {
            row["ip"]
            for row in conn.execute("SELECT ip FROM devices WHERE ip IS NOT NULL")
        }
        lookup = _label_lookup(_label_index(conn))

    devices: dict[str, dict[str, Any]] = {}
    for row in rows:
        src_labels = lookup(row["src_ip"])
        dst_labels = lookup(row["dst_ip"])
        labels = src_labels | dst_labels
        if not labels:
            continue
        for ip in {row["src_ip"], row["dst_ip"]}:
            if not _is_local_ip(ip, known_ips):
                continue
            item = devices.setdefault(
                ip,
                {
                    "ip": ip,
                    "flows": 0,
                    "packets": 0,
                    "octets": 0,
                    "last_seen_at": row["bucket_start"],
                    "labels": defaultdict(lambda: [0, 0, 0]),
                },
            )
            item["flows"] += row["flows"]
            item["packets"] += row["packets"]
            item["octets"] += row["octets"]
            item["last_seen_at"] = max(item["last_seen_at"], row["bucket_start"])
            for label in labels:
                totals = item["labels"][label]
                totals[0] += row["flows"]
                totals[1] += row["packets"]
                totals[2] += row["octets"]

    with get_conn() as conn:
        items: list[dict[str, Any]] = []
        ordered = sorted(
            devices.values(),
            key=lambda item: (item["octets"], item["packets"], item["flows"]),
            reverse=True,
        )
        for item in ordered[:limit]:
            label_totals = item.pop("labels")
            top = [
                {
                    "domain": label,
                    "flows": values[0],
                    "packets": values[1],
                    "octets": values[2],
                }
                for label, values in sorted(
                    label_totals.items(),
                    key=lambda pair: (pair[1][2], pair[1][0]),
                    reverse=True,
                )[:10]
            ]
            items.append(
                {
                    **item,
                    **_device_identity(conn, item["ip"]),
                    "domains": [entry["domain"] for entry in top],
                    "top_domains": top,
                }
            )
    return items


def top_lists(hours: int, limit: int) -> list[dict[str, Any]]:
    cutoff = _window(hours)["from"]
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT src_ip, dst_ip, flows, packets, octets, bucket_start
              FROM flow_stats
             WHERE bucket_start >= ?
            """,
            (cutoff,),
        ).fetchall()
        lookup = _label_lookup(_label_index(conn))
        top = _label_totals(rows, lookup)[:limit]
        items: list[dict[str, Any]] = []
        for item in top:
            ips = [
                row["ip"]
                for row in conn.execute(
                    "SELECT ip FROM ip_domain_map WHERE domain = ? ORDER BY ip",
                    (item["domain"],),
                ).fetchall()
            ]
            items.append(
                {
                    **item,
                    "ips": ips,
                    "ip_count": len(ips),
                }
            )
    return items


def timeseries(hours: int, bucket: str) -> list[dict[str, Any]]:
    cutoff = _window(hours)["from"]
    with get_conn() as conn:
        rows = conn.execute(
            """
            SELECT src_ip, dst_ip, flows, packets, octets, bucket_start
              FROM flow_stats
             WHERE bucket_start >= ?
            """,
            (cutoff,),
        ).fetchall()
        known_ips = {
            row["ip"]
            for row in conn.execute("SELECT ip FROM devices WHERE ip IS NOT NULL")
        }
        lookup = _label_lookup(_label_index(conn))

    device_counts: dict[str, set[str]] = defaultdict(set)
    points: dict[str, dict[str, Any]] = {}
    for row in rows:
        src_labels = lookup(row["src_ip"])
        dst_labels = lookup(row["dst_ip"])
        if not src_labels and not dst_labels:
            continue
        ts = row["bucket_start"]
        key = ts[:13] + ":00:00+00:00" if bucket == "hour" else ts
        point = points.setdefault(
            key, {"ts": key, "flows": 0, "packets": 0, "octets": 0, "devices": 0}
        )
        point["flows"] += row["flows"]
        point["packets"] += row["packets"]
        point["octets"] += row["octets"]
        for ip in (row["src_ip"], row["dst_ip"]):
            if _is_local_ip(ip, known_ips):
                device_counts[key].add(ip)
        point["devices"] = max(point["devices"], len(device_counts[key]))

    if bucket == "hour":
        start = _now().replace(minute=0, second=0, microsecond=0) - timedelta(
            hours=hours - 1
        )
        for offset in range(hours):
            key = _iso(start + timedelta(hours=offset))
            points.setdefault(
                key, {"ts": key, "flows": 0, "packets": 0, "octets": 0, "devices": 0}
            )
    return [points[key] for key in sorted(points)]


def prune_all() -> dict[str, Any]:
    """Convenience wrapper used by the NetFlow worker."""
    return prune()


def iter_domain_labels() -> Iterable[tuple[str, str]]:
    """Yield (ip, domain) pairs from the current reverse map."""
    with get_conn() as conn:
        rows = conn.execute("SELECT ip, domain FROM ip_domain_map").fetchall()
    for row in rows:
        yield row["ip"], row["domain"]
