"""Link ids and file metadata helpers."""

import base64
import binascii
import datetime
import logging
import mimetypes
import string

from pyrogram.types import (
    Animation,
    Audio,
    Document,
    Message,
    Photo,
    Sticker,
    Video,
    Voice,
)

from .config import Var

logger = logging.getLogger(__name__)

VIDEO_MIME_TYPES = {
    "video/mp4",
    "video/quicktime",
    "video/x-matroska",
    "video/webm",
    "video/x-msvideo",
    "video/avi",
    "video/ogg",
}


def _key():
    key = abs(Var.LOG_CHANNEL)
    return key or 961748927


def encode_id(message_id: int) -> str:
    raw = base64.urlsafe_b64encode(str(message_id * _key()).encode())
    return raw.decode().rstrip("=")


def decode_id(encoded: str):
    if not encoded or len(encoded) > 200:
        return None
    valid = set(string.ascii_letters + string.digits + "-_")
    if not set(encoded) <= valid:
        return None
    try:
        padding = "=" * (-len(encoded) % 4)
        decoded = base64.urlsafe_b64decode((encoded + padding).encode()).decode()
        value = int(decoded)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        return None
    if value % _key() != 0:
        return None
    message_id = value // _key()
    if message_id <= 0 or message_id > 2**63:
        return None
    return message_id


def media_of(message: Message):
    return (
        message.video
        or message.document
        or message.audio
        or message.animation
        or message.voice
        or message.photo
        or message.sticker
    )


def file_attr(message: Message):
    """Return (file_id, file_name, file_size, mime_type) for a message."""
    media = media_of(message)
    if media is None:
        return None, "file", 0, "application/octet-stream"

    file_id = getattr(media, "file_id", None)
    name = getattr(media, "file_name", None)
    size = getattr(media, "file_size", 0) or 0
    mime = getattr(media, "mime_type", None)
    unique = getattr(media, "file_unique_id", None) or f"media_{message.id}"

    if not name:
        guess = mimetypes.guess_extension(mime) if mime else None
        if guess:
            name = f"{unique}{guess}"
        elif isinstance(media, Photo):
            name = f"{unique}.jpg"
        elif isinstance(media, (Video, Animation)):
            name = f"{unique}.mp4"
        elif isinstance(media, Audio):
            name = f"{unique}.mp3"
        elif isinstance(media, Voice):
            name = f"{unique}.ogg"
        elif isinstance(media, Sticker):
            name = f"{unique}.webp"
        elif isinstance(media, Document):
            name = unique
        else:
            name = unique

    if not mime:
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"

    return file_id, name, int(size), mime


def is_video(mime: str) -> bool:
    return (mime or "").lower() in VIDEO_MIME_TYPES


def human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{value:.1f} TB"


# Message metadata is immutable once posted, so keep it briefly instead of
# paying an MTProto round trip on every range request.
_MESSAGE_CACHE: dict[int, tuple[float, Message]] = {}
MESSAGE_CACHE_TTL = 300.0


async def get_media_message(client, message_id: int) -> Message:
    """Fetch the stored message from the log channel and check link expiry."""
    import time as _time

    hit = _MESSAGE_CACHE.get(message_id)
    if hit is not None and (_time.monotonic() - hit[0]) < MESSAGE_CACHE_TTL:
        message = hit[1]
    else:
        message = await client.get_messages(chat_id=Var.LOG_CHANNEL, message_ids=message_id)
    if message is None or message.empty or media_of(message) is None:
        raise FileNotFoundError(f"Message {message_id} not found in log channel")

    _MESSAGE_CACHE[message_id] = (_time.monotonic(), message)
    while len(_MESSAGE_CACHE) > 256:
        _MESSAGE_CACHE.pop(next(iter(_MESSAGE_CACHE)))

    if Var.LINK_EXPIRY_SECONDS > 0 and isinstance(message.date, datetime.datetime):
        posted = message.date.replace(tzinfo=datetime.timezone.utc)
        age = (datetime.datetime.now(datetime.timezone.utc) - posted).total_seconds()
        if age > Var.LINK_EXPIRY_SECONDS:
            raise PermissionError("This link has expired")

    return message
