from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from .. import repositories as repo
from .. import resolver
from ..rsc import domain_targets, generate_rsc
from ..stats.repository import replace_reverse_map
from ..text_export import txt_response

router = APIRouter(tags=["export"])
logger = logging.getLogger(__name__)
_build_lock = asyncio.Lock()


async def _build() -> tuple[str, dict]:
    # One export at a time: concurrent previews/downloads used to multiply DNS
    # lookups and database writes until the whole service became unresponsive.
    async with _build_lock:
        return await _build_locked()


async def _build_locked() -> tuple[str, dict]:
    entries = repo.export_entries()
    values = repo.get_settings()
    targets = domain_targets(entries, values)
    resolved = await resolver.resolve_domains(targets)
    if targets and not any(resolved.values()):
        raise HTTPException(
            status_code=503,
            detail=(
                "DNS: не удалось разрешить ни одного домена. "
                "Экспорт остановлен, чтобы не очистить address-list."
            ),
        )
    # Карта IP -> домен нужна дашборду для сопоставления flow-записей
    # с записями address-list. Ошибка статистики не должна ломать экспорт.
    try:
        replace_reverse_map(resolved, entries)
    except Exception:
        logger.exception("Не удалось сохранить карту IP -> домен")

    return generate_rsc(entries, values, resolved)


@router.get("/api/export/preview")
async def preview() -> dict:
    content, stats = await _build()
    return {"content": content, "stats": stats}


async def _download_response() -> Response:
    content, _ = await _build()
    return Response(
        content=content,
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": 'attachment; filename="rscforge.rsc"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/export/download", include_in_schema=False)
async def ui_download() -> Response:
    """Download for the web UI (normal Basic auth, no export token)."""
    return await _download_response()


@router.get("/export.rsc", include_in_schema=False)
async def download() -> Response:
    """MikroTik endpoint (export token or Basic auth)."""
    return await _download_response()


@router.get("/api/export.txt")
@router.get("/api/export/txt", include_in_schema=False)
def download_txt() -> Response:
    """Download the active address-list entries as a plain TXT list."""
    entries = repo.export_entries()
    values = [entry["normalized"] for entry in entries]
    list_name = (repo.get_settings().get("list_name") or "rscforge").strip()
    return txt_response(values, f"{list_name}.txt")
