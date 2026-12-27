"""HTTP routes: /stream/{id} for playback, /dl/{id} for download, /health."""

import asyncio
import logging

from aiohttp import web

from .config import Var
from .links import decode_id, encode_id, file_attr, get_media_message, is_video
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
    activity = request.app.get("activity")
    if activity is not None:
        activity.touch()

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
        # The bytes behind a link never change, so let the player keep them.
        "Cache-Control": "private, max-age=86400, immutable",
        "Content-Disposition": f'inline; filename="{file_name}"',
    }

    # Our own extraction process reads the file back through this route. It
    # asks for one long range and stops at the first connection close, so a
    # capped range would hand it a truncated file. Local callers get the whole
    # range; everyone else keeps the cap.
    local_caller = request.remote in ("127.0.0.1", "::1", "::ffff:127.0.0.1")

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
        if not local_caller and end - start + 1 > Var.MAX_RANGE_BYTES:
            end = start + Var.MAX_RANGE_BYTES - 1
        headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
        headers["Content-Length"] = str(end - start + 1)
        status = 206
    else:
        headers["Content-Length"] = str(file_size)

    response = web.StreamResponse(status=status, headers=headers)
    await response.prepare(request)

    length = end - start + 1
    # Read aligned blocks that match the request: a 64 KB range reads 64 KB
    # instead of a whole MiB, and the block cache serves repeats from RAM.
    block_size = ByteStreamer.read_size_for(length)
    aligned = (start // block_size) * block_size
    skip = start - aligned
    position = aligned
    remaining = length
    needed = skip + length
    produced = 0
    sent = 0
    first = True
    pending = None
    try:
        while produced < needed:
            if pending is not None:
                data = await pending
                pending = None
            else:
                data = await streamer.read_block(file_id, position, block_size)
            if not data:
                logger.warning("Telegram returned no more bytes for %s", message_id)
                break
            position += len(data)
            produced += len(data)
            # Start the next block now so Telegram works while we write.
            if produced < needed:
                pending = asyncio.ensure_future(
                    streamer.read_block(file_id, position, block_size)
                )
            chunk = data
            if first:
                first = False
                if skip:
                    chunk = chunk[skip:]
            if len(chunk) > remaining:
                chunk = chunk[:remaining]
            if not chunk:
                continue
            await response.write(memoryview(chunk))
            remaining -= len(chunk)
            sent += len(chunk)
    except (ConnectionResetError, BrokenPipeError, asyncio.CancelledError):
        logger.info("Client disconnected during %s", message_id)
        return response
    finally:
        if pending is not None:
            pending.cancel()

    logger.info("Served %s bytes for message %s", sent, message_id)
    return response


async def subtitle_route(request: web.Request):
    """Serve one embedded subtitle track as plain SRT text.

    The link is /subs/{video id}/{stream index}. Nothing about it depends on
    process memory, so it still works after a restart: the track is simply
    extracted again the first time it is asked for.
    """
    client = request.app["client"]
    service = request.app["subtitles"]

    encoded = request.match_info["encoded_id_str"]
    message_id = decode_id(encoded)
    if message_id is None:
        raise web.HTTPBadRequest(text="Invalid link")
    try:
        index = int(request.match_info["index"])
    except (KeyError, ValueError):
        raise web.HTTPBadRequest(text="Invalid subtitle track")

    try:
        message = await get_media_message(client, message_id)
    except FileNotFoundError:
        raise web.HTTPNotFound(text="File not found")
    except PermissionError:
        raise web.HTTPGone(text="Link expired")

    _, file_name, _, _ = file_attr(message)
    try:
        tracks = await service.tracks(encoded, message_id)
    except Exception:  # noqa: BLE001 - report a readable reason, not a traceback
        logger.exception("Could not read the tracks of message %s", message_id)
        raise web.HTTPBadGateway(text="Could not read this file's subtitle tracks")

    track = next((item for item in tracks if item.index == index), None)
    if track is None:
        raise web.HTTPNotFound(text="No subtitle track with that number in this file")
    if not track.text:
        raise web.HTTPUnsupportedMediaType(
            text="This subtitle track is image based, so there is no text to extract"
        )

    try:
        data = await service.srt(encoded, message_id, index)
    except RuntimeError as error:
        logger.warning("Subtitle extraction failed for %s/%s: %s", message_id, index, error)
        raise web.HTTPBadGateway(text=f"Could not extract the subtitles: {error}")
    except Exception:  # noqa: BLE001
        logger.exception("Subtitle extraction failed for %s/%s", message_id, index)
        raise web.HTTPBadGateway(text="Could not extract the subtitles")

    stem = (file_name or "subtitles").rsplit(".", 1)[0] or "subtitles"
    stem = "".join(ch for ch in stem if ch not in '\\"/\r\n\t')[:80] or "subtitles"
    suffix = f".{track.language.lower()}" if track.language else ""
    filename = f"{stem}{suffix}.srt"

    return web.Response(
        body=data,
        headers={
            "Content-Type": "application/x-subrip",
            "Content-Length": str(len(data)),
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "private, max-age=86400",
            "Access-Control-Allow-Origin": "*",
        },
    )


async def stream_route(request: web.Request):
    return await _serve(request, require_video=True)


async def download_route(request: web.Request):
    return await _serve(request, require_video=False)


async def health_route(request: web.Request):
    client = request.app["client"]
    service = request.app.get("subtitles")
    return web.json_response(
        {
            "ok": True,
            "telegram_connected": bool(getattr(client, "is_connected", False)),
            "bot": getattr(getattr(client, "me", None), "username", None),
            "subtitles": bool(service is not None and service.available()),
        }
    )
