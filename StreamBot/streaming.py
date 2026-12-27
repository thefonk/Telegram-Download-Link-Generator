"""HTTP routes: /stream/{id} for playback, /dl/{id} for download, /health."""

import asyncio
import logging

from aiohttp import web

from .config import Var
from .links import decode_id, file_attr, get_media_message, is_video
from .streamer import ByteStreamer

logger = logging.getLogger(__name__)


def _parse_range(header: str, size: int):
    """Parse a single Range header. Returns (start, end) or None if invalid."""
    if not header or not header.startswith("bytes="):
        return None
    spec = header[6:].split(",")[0].strip()
    if "-" not in spec:
        return None
    first, last = spec.split("-", 1)
    try:
        if first == "":
            length = int(last)
            if length <= 0:
                return None
            start = max(size - length, 0)
            end = size - 1
        else:
            start = int(first)
            end = int(last) if last else size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        return None
    return start, min(end, size - 1)


async def _serve(request: web.Request, require_video: bool):
    client = request.app["client"]
    streamer: ByteStreamer = request.app["streamer"]

    message_id = decode_id(request.match_info["encoded_id_str"])
    if message_id is None:
        raise web.HTTPBadRequest(text="Invalid link")

    try:
        message = await get_media_message(client, message_id)
    except FileNotFoundError:
        raise web.HTTPNotFound(text="File not found")
    except PermissionError:
        raise web.HTTPGone(text="Link expired")

    _, file_name, file_size, mime = file_attr(message)
    if require_video and not is_video(mime):
        raise web.HTTPBadRequest(text="Not a video file")

    file_id = await streamer.get_file_properties(message_id)
    file_size = getattr(file_id, "file_size", 0) or file_size
    if not file_size:
        raise web.HTTPBadRequest(text="Empty file")

    headers = {
        "Content-Type": mime,
        "Accept-Ranges": "bytes",
        "Cache-Control": "no-cache, no-store, must-revalidate",
        "Content-Disposition": f'inline; filename="{file_name}"',
    }

    start, end = 0, file_size - 1
    status = 200
    range_header = request.headers.get("Range")
    if range_header:
        parsed = _parse_range(range_header, file_size)
        if parsed is None:
            raise web.HTTPRequestRangeNotSatisfiable(
                headers={"Content-Range": f"bytes */{file_size}"}
            )
        start, end = parsed
        if end - start + 1 > Var.MAX_RANGE_BYTES:
            end = start + Var.MAX_RANGE_BYTES - 1
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        headers["Content-Length"] = str(end - start + 1)
        status = 206
    else:
        headers["Content-Length"] = str(file_size)

    response = web.StreamResponse(status=status, headers=headers)
    await response.prepare(request)

    # Telegram only serves from an offset that is a multiple of the chunk it
    # is asked for, so start at the 1 MiB boundary below `start` and drop the
    # bytes before it.
    aligned = (start // Var.CHUNK_SIZE) * Var.CHUNK_SIZE
    skip = start - aligned
    position = aligned
    remaining = end - start + 1
    sent = 0
    first = True
    try:
        while remaining > 0:
            produced = False
            async for chunk in streamer.stream(file_id, position, remaining + skip):
                produced = True
                position += len(chunk)
                if first:
                    first = False
                    chunk = chunk[skip:]
                    if not chunk:
                        continue
                if len(chunk) > remaining:
                    chunk = chunk[:remaining]
                await response.write(chunk)
                remaining -= len(chunk)
                sent += len(chunk)
                if remaining <= 0:
                    break
            if not produced:
                logger.warning("Telegram returned no more bytes for %s", message_id)
                break
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        logger.info("Client disconnected during %s", message_id)
        return response

    logger.info("Served %s bytes for message %s", sent, message_id)
    return response


async def stream_route(request: web.Request):
    return await _serve(request, require_video=True)


async def download_route(request: web.Request):
    return await _serve(request, require_video=False)


async def health_route(request: web.Request):
    client = request.app["client"]
    return web.json_response(
        {
            "ok": True,
            "telegram_connected": bool(getattr(client, "is_connected", False)),
            "bot": getattr(getattr(client, "me", None), "username", None),
        }
    )
