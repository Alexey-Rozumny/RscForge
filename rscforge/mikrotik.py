"""Запуск скрипта обновления на MikroTik через классический API (8728).

Скрипт создаётся на роутере заранее: он сам делает /tool fetch и /import.
Сервер только инициирует его выполнение, поэтому учётные данные RscForge
не попадают в конфигурацию MikroTik.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from .config import settings

logger = logging.getLogger(__name__)


class MikroTikError(RuntimeError):
    """Ошибка подключения или запуска скрипта на MikroTik."""


class MikroTikNotConfigured(MikroTikError):
    """Интеграция с MikroTik не настроена."""


def status() -> dict[str, Any]:
    return {
        "configured": settings.mikrotik_enabled,
        "host": settings.mikrotik_host or None,
        "port": settings.mikrotik_port,
        "script": settings.mikrotik_script or None,
    }


async def run_update_script() -> dict[str, Any]:
    """Выполнить /system/script/run и вернуть результат запуска."""
    if not settings.mikrotik_enabled:
        raise MikroTikNotConfigured(
            "MikroTik API не настроен: задайте RSCFORGE_MIKROTIK_HOST, "
            "RSCFORGE_MIKROTIK_USERNAME и (при необходимости) RSCFORGE_MIKROTIK_PASSWORD"
        )

    try:
        from librouteros import async_connect
    except ImportError as exc:
        raise MikroTikError("Не установлена зависимость librouteros") from exc

    api: Any = None
    try:
        api = await async_connect(
            host=settings.mikrotik_host,
            port=settings.mikrotik_port,
            username=settings.mikrotik_username,
            password=settings.mikrotik_password,
            timeout=settings.mikrotik_timeout,
        )

        scripts = api.path("/system/script")
        script_id = None
        async for script in scripts:
            if script.get("name") == settings.mikrotik_script:
                script_id = script.get(".id")
                break

        if not script_id:
            raise MikroTikError(
                f'Скрипт "{settings.mikrotik_script}" не найден на MikroTik'
            )

        # Результат команды нужно прочитать: librouteros возвращает генератор.
        async for _reply in scripts("run", **{".id": script_id}):
            pass
        logger.info(
            "MikroTik %s: запущен скрипт %s",
            settings.mikrotik_host,
            settings.mikrotik_script,
        )
        return {
            "ok": True,
            "host": settings.mikrotik_host,
            "script": settings.mikrotik_script,
        }
    except MikroTikError:
        raise
    except asyncio.TimeoutError as exc:
        raise MikroTikError(
            f"Таймаут MikroTik API ({settings.mikrotik_timeout:g} с): "
            "скрипт не успел завершиться. Увеличьте RSCFORGE_MIKROTIK_TIMEOUT "
            "и idle-timeout у /tool fetch."
        ) from exc
    except Exception as exc:
        logger.warning("MikroTik API %s: %s", settings.mikrotik_host, exc)
        raise MikroTikError(f"Ошибка MikroTik API: {str(exc)[:300]}") from exc
    finally:
        if api is not None:
            try:
                await api.close()
            except Exception:
                pass
