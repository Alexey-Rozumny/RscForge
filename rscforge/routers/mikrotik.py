from __future__ import annotations

from fastapi import APIRouter, HTTPException

from .. import mikrotik
from ..mikrotik import MikroTikError, MikroTikNotConfigured

router = APIRouter(prefix="/api/mikrotik", tags=["mikrotik"])


@router.get("")
def status() -> dict:
    """Состояние интеграции (без секретов)."""
    return mikrotik.status()


@router.post("/run")
async def run() -> dict:
    """Запустить на MikroTik скрипт fetch + import через API."""
    try:
        return await mikrotik.run_update_script()
    except MikroTikNotConfigured as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except MikroTikError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
