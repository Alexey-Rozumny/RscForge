from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppSettings:
    data_dir: Path
    db_path: Path
    uploads_dir: Path
    username: str
    password: str
    export_token: str
    host: str
    port: int
    fetch_timeout: float
    max_fetch_bytes: int
    max_upload_bytes: int
    dns_cache_ttl: float
    dns_timeout: float
    dns_total_timeout: float
    dns_concurrency: int
    mikrotik_host: str
    mikrotik_port: int
    mikrotik_username: str
    mikrotik_password: str
    mikrotik_script: str
    mikrotik_timeout: float
    netflow_enabled: bool
    netflow_host: str
    netflow_port: int
    netflow_flush_seconds: float
    netflow_queue_size: int
    dhcp_poll_minutes: int
    stats_retention_minutes: int

    @property
    def mikrotik_enabled(self) -> bool:
        return bool(
            self.mikrotik_host and self.mikrotik_username and self.mikrotik_script
        )


def load_settings() -> AppSettings:
    data_dir = Path(os.getenv("RSCFORGE_DATA_DIR", "data")).expanduser().resolve()
    db_path = Path(
        os.getenv("RSCFORGE_DB_PATH", str(data_dir / "rscforge.db"))
    ).expanduser().resolve()
    return AppSettings(
        data_dir=data_dir,
        db_path=db_path,
        uploads_dir=data_dir / "uploads",
        username=os.getenv("RSCFORGE_USERNAME", "admin"),
        password=os.getenv("RSCFORGE_PASSWORD", ""),
        export_token=os.getenv("RSCFORGE_EXPORT_TOKEN", ""),
        host=os.getenv("RSCFORGE_HOST", "0.0.0.0"),
        port=int(os.getenv("RSCFORGE_PORT", "8000")),
        fetch_timeout=float(os.getenv("RSCFORGE_FETCH_TIMEOUT", "30")),
        max_fetch_bytes=int(
            os.getenv("RSCFORGE_MAX_FETCH_BYTES", str(16 * 1024 * 1024))
        ),
        max_upload_bytes=int(
            os.getenv("RSCFORGE_MAX_UPLOAD_BYTES", str(16 * 1024 * 1024))
        ),
        dns_cache_ttl=float(os.getenv("RSCFORGE_DNS_CACHE_TTL", "600")),
        dns_timeout=float(os.getenv("RSCFORGE_DNS_TIMEOUT", "5")),
        dns_total_timeout=max(
            1.0, float(os.getenv("RSCFORGE_DNS_TOTAL_TIMEOUT", "20"))
        ),
        dns_concurrency=max(1, int(os.getenv("RSCFORGE_DNS_CONCURRENCY", "32"))),
        mikrotik_host=os.getenv("RSCFORGE_MIKROTIK_HOST", "").strip(),
        mikrotik_port=int(os.getenv("RSCFORGE_MIKROTIK_PORT", "8728")),
        mikrotik_username=os.getenv("RSCFORGE_MIKROTIK_USERNAME", "admin").strip(),
        mikrotik_password=os.getenv("RSCFORGE_MIKROTIK_PASSWORD", ""),
        mikrotik_script=os.getenv("RSCFORGE_MIKROTIK_SCRIPT", "rscforge-update").strip(),
        mikrotik_timeout=float(os.getenv("RSCFORGE_MIKROTIK_TIMEOUT", "600")),
        netflow_enabled=os.getenv("RSCFORGE_NETFLOW_ENABLED", "true").strip().lower()
        in {"1", "true", "yes", "on"},
        netflow_host=os.getenv("RSCFORGE_NETFLOW_HOST", "0.0.0.0").strip(),
        netflow_port=int(os.getenv("RSCFORGE_NETFLOW_PORT", "2055")),
        netflow_flush_seconds=float(os.getenv("RSCFORGE_NETFLOW_FLUSH_SECONDS", "5")),
        netflow_queue_size=max(
            100, int(os.getenv("RSCFORGE_NETFLOW_QUEUE_SIZE", "10000"))
        ),
        dhcp_poll_minutes=max(1, int(os.getenv("RSCFORGE_DHCP_POLL_MINUTES", "5"))),
        stats_retention_minutes=max(
            60, int(os.getenv("RSCFORGE_STATS_RETENTION_MINUTES", str(7 * 24 * 60)))
        ),
    )


settings = load_settings()
