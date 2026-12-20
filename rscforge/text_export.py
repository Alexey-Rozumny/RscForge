from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import quote

from fastapi.responses import Response


def build_txt(values: Iterable[str]) -> str:
    lines = [str(value).strip() for value in values if str(value).strip()]
    return ("\n".join(lines) + "\n") if lines else ""


def _safe_ascii_filename(filename: str) -> str:
    stem = filename[:-4] if filename.lower().endswith(".txt") else filename
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", stem).strip("._") or "list"
    return f"{stem}.txt"


def txt_response(values: Iterable[str], filename: str) -> Response:
    filename = filename.strip() or "list.txt"
    if not filename.lower().endswith(".txt"):
        filename += ".txt"
    fallback = _safe_ascii_filename(filename)
    disposition = (
        f'attachment; filename="{fallback}"; '
        f"filename*=UTF-8''{quote(filename, safe='')}"
    )
    return Response(
        content=build_txt(values),
        media_type="text/plain; charset=utf-8",
        headers={
            "Content-Disposition": disposition,
            "Cache-Control": "no-store",
        },
    )
