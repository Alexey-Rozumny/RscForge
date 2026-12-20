from __future__ import annotations

import ipaddress
import threading
import time
from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence

from ..config import settings
from ..db import get_conn
from ..repositories import utcnow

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


@lru_cache(maxsize=65536)
def _is_local_network(ip: str) -> bool:
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if address.version == 6:
        return address.is_loopback or address.is_link_local or address.is_private
    return any(address in network for network in _LOCAL_IPV4)


def _is_local_ip(ip: str, known_ips: set[str]) -> bool:
    """Only LAN-local addresses are shown as devices.

    NetFlow also contains public peers. ``ipaddress.is_private`` is too broad
    here: it also classifies TEST-NET documentation ranges as private, so the
    usual RFC1918 networks are listed explicitly. DHCP leases always win.
    """
    if ip in known_ips:
        return True
    return _is_local_network(ip)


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
    invalidate_stats_cache()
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

    @property
    def has_networks(self) -> bool:
        return bool(self.tries[4] or self.tries[6])

    def labels_for(self, ip: str) -> frozenset[str]:
        labels = set(self.exact.get(ip, ()))
        try:
            address = ipaddress.ip_address(ip)
        except ValueError:
            return frozenset(labels)
        node = self.tries[address.version]
        value = int(address)
        for shift in range(address.max_prefixlen - 1, -1, -1):
            node = node.get((value >> shift) & 1)
            if node is None:
                break
            labels.update(node.get("labels", ()))
        return frozenset(labels)


def _label_index(conn: Any) -> _LabelIndex:
    exact: dict[str, set[str]] = defaultdict(set)
    networks: list[tuple[Any, str]] = []
    for row in conn.execute("SELECT ip, domain FROM ip_domain_map").fetchall():
        address, label = row["ip"], row["domain"]
        try:
            if "/" in address:
                network = ipaddress.ip_network(address, strict=False)
                # Host routes (/32, /128) are ordinary exact-IP labels. Keeping
                # them out of the trie avoids a 32-level walk per endpoint and
                # lets the dashboard use the index-only exact-match query.
                if network.prefixlen == network.max_prefixlen:
                    exact[str(network.network_address)].add(label)
                else:
                    networks.append((network, label))
            else:
                exact[address].add(label)
        except ValueError:
            continue
    return _LabelIndex(exact, networks)


_DASHBOARD_TTL_SECONDS = 15.0
_DASHBOARD_MAX_ENTRIES = 16

_dashboard_cache: "OrderedDict[tuple[str, int, str], tuple[float, dict[str, Any]]]" = (
    OrderedDict()
)
_dashboard_lock = threading.Lock()
_build_lock = threading.Lock()

_index_lock = threading.Lock()
_index_cache: _LabelIndex | None = None


def invalidate_stats_cache() -> None:
    """Drop cached aggregates and the parsed address map.

    Called after the IP -> label map changes (export) or the schema is
    (re)created, so the next dashboard request reads fresh data.
    """
    global _index_cache
    with _dashboard_lock:
        _dashboard_cache.clear()
    with _index_lock:
        _index_cache = None


def init_stats_db() -> None:
    """Create statistics tables and reset cached aggregates."""
    from .schema import init_stats_db as _init_stats_db

    _init_stats_db()
    invalidate_stats_cache()


def _cached_label_index(conn: Any) -> _LabelIndex:
    global _index_cache
    with _index_lock:
        if _index_cache is None:
            _index_cache = _label_index(conn)
        return _index_cache


def _label_lookup(index: _LabelIndex) -> Callable[[str], frozenset[str]]:
    """Cache label matching per request.

    A 24-hour window contains many rows for the same few IPs. Without this
    cache every row scans the full CIDR list again, which is slow for large
    address-lists.
    """
    cache: dict[str, frozenset[str]] = {}

    def lookup(ip: str) -> frozenset[str]:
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


_DASHBOARD_DEVICE_LIMIT = 100
_DASHBOARD_LIST_LIMIT = 100


def _build_dashboard(hours: int, bucket: str) -> dict[str, Any]:
    """Build every dashboard block in one pass over the flow table.

    The four API blocks used to run the same full scan and the same label
    matching independently. On a busy NetFlow database that meant four
    multi-second CPU-bound requests competing for the GIL, which produced the
    client-side timeouts.

    Rows are first aggregated in SQL by time bucket and IP pair (ports and
    protocols are irrelevant for the dashboard), and only endpoints that match
    the address-list map are fetched into Python. That keeps a 24-hour window
    with millions of NetFlow rows fast.
    """
    cutoff = _window(hours)["from"]

    with get_conn() as conn:
        known_ips = {
            row["ip"]
            for row in conn.execute("SELECT ip FROM devices WHERE ip IS NOT NULL")
        }
        index = _cached_label_index(conn)
        lookup = _label_lookup(index)

        local_cache: dict[str, bool] = {}

        def is_local(ip: str) -> bool:
            value = local_cache.get(ip)
            if value is None:
                value = _is_local_ip(ip, known_ips)
                local_cache[ip] = value
            return value

        records = 0
        hits = 0
        packets = 0
        octets = 0
        src_ips: set[str] = set()
        dst_ips: set[str] = set()
        local_ips: set[str] = set()

        device_counts: dict[str, set[str]] = defaultdict(set)
        points: dict[str, dict[str, Any]] = {}
        devices: dict[str, dict[str, Any]] = {}
        label_totals: dict[str, dict[str, Any]] = {}

        if index.has_networks:
            # CIDR labels can match arbitrary endpoints, so discover the
            # endpoints that actually exist in the window first. With only
            # exact-IP labels the indexed join below is enough and we avoid
            # scanning/distinct-ing every flow row in the window.
            endpoints = conn.execute(
                """
                SELECT ip FROM (
                    SELECT DISTINCT src_ip AS ip
                      FROM flow_stats
                     WHERE bucket_start >= ?
                    UNION
                    SELECT DISTINCT dst_ip AS ip
                      FROM flow_stats
                     WHERE bucket_start >= ?
                )
                """,
                (cutoff, cutoff),
            ).fetchall()
            matched_ips = [row["ip"] for row in endpoints if lookup(row["ip"])]
        else:
            matched_ips = list(index.exact)

        if matched_ips:
            conn.execute("CREATE TEMP TABLE matched_ips(ip TEXT PRIMARY KEY)")
            conn.executemany(
                "INSERT OR IGNORE INTO matched_ips(ip) VALUES (?)",
                ((ip,) for ip in matched_ips),
            )
            if bucket == "hour":
                bucket_expr = "substr(bucket_start, 1, 13)"
            else:
                bucket_expr = "bucket_start"
            rows = conn.execute(
                f"""
                SELECT {bucket_expr} AS bucket_key,
                       src_ip, dst_ip,
                       SUM(flows) AS flows,
                       SUM(packets) AS packets,
                       SUM(octets) AS octets,
                       COUNT(*) AS row_count,
                       MAX(bucket_start) AS last_bucket
                  FROM flow_stats
                 WHERE bucket_start >= ?
                   AND (
                       src_ip IN (SELECT ip FROM matched_ips)
                       OR dst_ip IN (SELECT ip FROM matched_ips)
                   )
                 GROUP BY {bucket_expr}, src_ip, dst_ip
                """,
                (cutoff,),
            )
            for row in rows:
                src = row["src_ip"]
                dst = row["dst_ip"]
                src_labels = lookup(src)
                dst_labels = lookup(dst)
                if not src_labels and not dst_labels:
                    continue
                labels = src_labels | dst_labels
                flow_count = row["flows"]
                packet_count = row["packets"]
                octet_count = row["octets"]
                last_bucket = row["last_bucket"]

                records += row["row_count"]
                hits += flow_count
                packets += packet_count
                octets += octet_count
                src_ips.add(src)
                dst_ips.add(dst)

                bucket_key = row["bucket_key"]
                if bucket == "hour":
                    key = bucket_key + ":00:00+00:00"
                else:
                    key = bucket_key
                point = points.get(key)
                if point is None:
                    point = points[key] = {
                        "ts": key,
                        "flows": 0,
                        "packets": 0,
                        "octets": 0,
                        "devices": 0,
                    }
                point["flows"] += flow_count
                point["packets"] += packet_count
                point["octets"] += octet_count

                for ip in {src, dst}:
                    if not is_local(ip):
                        continue
                    local_ips.add(ip)
                    device_counts[key].add(ip)

                    item = devices.get(ip)
                    if item is None:
                        item = devices[ip] = {
                            "ip": ip,
                            "flows": 0,
                            "packets": 0,
                            "octets": 0,
                            "last_seen_at": last_bucket,
                            "labels": defaultdict(lambda: [0, 0, 0]),
                        }
                    item["flows"] += flow_count
                    item["packets"] += packet_count
                    item["octets"] += octet_count
                    if last_bucket > item["last_seen_at"]:
                        item["last_seen_at"] = last_bucket
                    for label in labels:
                        totals = item["labels"][label]
                        totals[0] += flow_count
                        totals[1] += packet_count
                        totals[2] += octet_count

                for label in labels:
                    item = label_totals.get(label)
                    if item is None:
                        item = label_totals[label] = {
                            "domain": label,
                            "flows": 0,
                            "packets": 0,
                            "octets": 0,
                            "last_seen_at": last_bucket,
                        }
                    item["flows"] += flow_count
                    item["packets"] += packet_count
                    item["octets"] += octet_count
                    if last_bucket > item["last_seen_at"]:
                        item["last_seen_at"] = last_bucket

        for key, ips in device_counts.items():
            points[key]["devices"] = len(ips)

        if bucket == "hour":
            start = _now().replace(minute=0, second=0, microsecond=0) - timedelta(
                hours=hours - 1
            )
            for offset in range(hours):
                key = _iso(start + timedelta(hours=offset))
                points.setdefault(
                    key,
                    {"ts": key, "flows": 0, "packets": 0, "octets": 0, "devices": 0},
                )

        device_items: list[dict[str, Any]] = []
        ordered = sorted(
            devices.values(),
            key=lambda item: (item["octets"], item["packets"], item["flows"]),
            reverse=True,
        )
        for item in ordered[:_DASHBOARD_DEVICE_LIMIT]:
            label_totals_by_device = item.pop("labels")
            top = [
                {
                    "domain": label,
                    "flows": values[0],
                    "packets": values[1],
                    "octets": values[2],
                }
                for label, values in sorted(
                    label_totals_by_device.items(),
                    key=lambda pair: (pair[1][2], pair[1][0]),
                    reverse=True,
                )[:10]
            ]
            device_items.append(
                {
                    **item,
                    **_device_identity(conn, item["ip"]),
                    "domains": [entry["domain"] for entry in top],
                    "top_domains": top,
                }
            )

        list_items: list[dict[str, Any]] = []
        ordered_labels = sorted(
            label_totals.values(),
            key=lambda item: (item["octets"], item["flows"]),
            reverse=True,
        )
        for item in ordered_labels[:_DASHBOARD_LIST_LIMIT]:
            ips = [
                row["ip"]
                for row in conn.execute(
                    "SELECT ip FROM ip_domain_map WHERE domain = ? ORDER BY ip",
                    (item["domain"],),
                ).fetchall()
            ]
            list_items.append({**item, "ips": ips, "ip_count": len(ips)})

    return {
        "summary": {
            "flows": {
                "records": records,
                "hits": hits,
                "packets": packets,
                "octets": octets,
                "unique_src_ips": len(src_ips),
                "unique_dst_ips": len(dst_ips),
            },
            "devices": {
                "known": len(known_ips),
                "active": len(local_ips & known_ips),
                "active_ips": len(local_ips),
            },
        },
        "devices": device_items,
        "lists": list_items,
        "timeseries": [points[key] for key in sorted(points)],
    }


def dashboard(hours: int, bucket: str = "hour") -> dict[str, Any]:
    """Return all dashboard blocks, sharing one calculation across requests.

    The sidebar fetches four endpoints at once. Without single-flight each
    thread rebuilt the same aggregates, multiplying both CPU time and SQLite
    pressure. Results are cached briefly so the 60-second auto-refresh also
    reuses a single pass.
    """
    key = (str(settings.db_path), hours, bucket)
    with _dashboard_lock:
        cached = _dashboard_cache.get(key)
        if cached is not None and cached[0] > time.monotonic():
            _dashboard_cache.move_to_end(key)
            return cached[1]

    with _build_lock:
        with _dashboard_lock:
            cached = _dashboard_cache.get(key)
            if cached is not None and cached[0] > time.monotonic():
                _dashboard_cache.move_to_end(key)
                return cached[1]
        data = _build_dashboard(hours, bucket)
        with _dashboard_lock:
            _dashboard_cache[key] = (time.monotonic() + _DASHBOARD_TTL_SECONDS, data)
            _dashboard_cache.move_to_end(key)
            while len(_dashboard_cache) > _DASHBOARD_MAX_ENTRIES:
                _dashboard_cache.popitem(last=False)
        return data


def summary(hours: int) -> dict[str, Any]:
    return dashboard(hours)["summary"]


def top_devices(hours: int, limit: int) -> list[dict[str, Any]]:
    return dashboard(hours)["devices"][:limit]


def top_lists(hours: int, limit: int) -> list[dict[str, Any]]:
    return dashboard(hours)["lists"][:limit]


def timeseries(hours: int, bucket: str) -> list[dict[str, Any]]:
    return dashboard(hours, bucket)["timeseries"]


def prune_all() -> dict[str, Any]:
    """Convenience wrapper used by the NetFlow worker."""
    return prune()


def iter_domain_labels() -> Iterable[tuple[str, str]]:
    """Yield (ip, domain) pairs from the current reverse map."""
    with get_conn() as conn:
        rows = conn.execute("SELECT ip, domain FROM ip_domain_map").fetchall()
    for row in rows:
        yield row["ip"], row["domain"]
