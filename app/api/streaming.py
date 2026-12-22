"""Serves stored files over HTTP, including the byte ranges video players ask for."""

import re
from collections.abc import Iterator
from itertools import chain
from typing import Literal
from urllib.parse import quote

from fastapi import HTTPException, Request, Response
from fastapi.responses import StreamingResponse

from app.core.models import File
from app.core.vault import Vault

# Files never change, but may be deleted.
CACHE_CONTROL = "private, max-age=3600"

# Types that are safe to display. Others, such as HTML or SVG, could run scripts.
_SAFE_INLINE = re.compile(r"(image/(?!svg)|video/|audio/|application/pdf$|text/plain$)")


def file_response(
    vault: Vault, file: File, request: Request, disposition: Literal["inline", "attachment"]
) -> Response:
    etag = f'"{file.sha256}"'
    headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": CACHE_CONTROL,
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(file.name, safe='')}",
        "ETag": etag,
        "X-Content-Type-Options": "nosniff",
    }
    if not _SAFE_INLINE.match(file.mime_type):
        headers["Content-Security-Policy"] = "sandbox"
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)

    start, stop, status = 0, file.size, 200
    if_range = request.headers.get("if-range")
    wanted = parse_range(request.headers.get("range"), file.size)
    if wanted and if_range in (None, etag):
        start, stop = wanted
        status = 206
        headers["Content-Range"] = f"bytes {start}-{stop - 1}/{file.size}"
    headers["Content-Length"] = str(stop - start)
    return StreamingResponse(
        start_reading(vault.read(file, start, stop)),
        status_code=status,
        headers=headers,
        media_type=file.mime_type,
    )


def start_reading(blocks: Iterator[bytes]) -> Iterator[bytes]:
    """Fetch the first block now, so an unreadable file gives an error, not a broken reply."""
    return chain([next(blocks, b"")], blocks)


def parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Return the requested start and end (exclusive), or None to send everything.

    Servers may ignore ranges they do not support, such as several at once.
    """
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header or "", re.ASCII)
    if not match or match[0] == "bytes=-":
        return None
    first, last = match.groups()
    if not first:  # the last N bytes
        start, stop = max(0, size - int(last)), size
    else:
        start = int(first)
        stop = min(size, int(last) + 1) if last else size
        if last and int(last) < start:
            return None
    if start >= stop:
        raise HTTPException(416, "range not satisfiable", {"Content-Range": f"bytes */{size}"})
    return start, stop
