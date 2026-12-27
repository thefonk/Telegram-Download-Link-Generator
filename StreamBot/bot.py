"""Telegram side: take a video, store it in the log channel, answer with a link."""

import html
import logging

from pyrogram import Client, enums, filters
from pyrogram.types import Message

from .config import Var
from .links import encode_id, file_attr, is_video

logger = logging.getLogger(__name__)

# Telegram rejects a message whose text is over 4096 characters, so the file
# name gets whatever room is left after the fixed parts of the reply.
MAX_MESSAGE_CHARS = 4096
MESSAGE_BUDGET = 4000

START_TEXT = (
    "\U0001F44BHello User!\n\n"
    "Send me a video and I will reply with a direct streaming link you can "
    "paste into SubSpeak App."
)

HELP_TEXT = (
    "How it works\n"
    "1. Send a video here.\n"
    "2. I store it and reply with a link.\n"
    "3. Paste that link into SubSpeak, or open it in any video player.\n\n"
    "Seeking works. A link never expires unless the server sets an expiry."
)

REPLY_HEAD = "<b>Here You Go!</b>\n\n<b>Your File:</b>\n"
REPLY_STREAM = "\n\n<b>Streaming Link:</b>\n"
REPLY_DOWNLOAD = "\n\n<b>Download Link:</b>\n"
REPLY_TAIL = (
    "\n\n<b>To Play:</b>\n"
    "In SUBSpeak App &gt; Click \"Add\" &gt; Choose \"Stream Online\" &gt; "
    "Paste the Streaming Link &gt; Hit Play\n\n"
    "<i>Note: if your video file contains embedded subtitles file the app will "
    "automatically import them.\n"
    "If not, you might need to import subtitles file manually</i>"
)


def _escape(value: str) -> str:
    """Escape text for Telegram's HTML parse mode."""
    return html.escape(value or "", quote=False)


def _fit_name(name: str, budget: int) -> str:
    """Trim a raw file name until its escaped form fits `budget` characters."""
    name = (name or "file").strip() or "file"
    if len(_escape(name)) <= budget:
        return _escape(name)
    low, high = 0, min(len(name), budget)
    while low < high:
        middle = (low + high + 1) // 2
        if len(_escape(name[:middle])) <= budget:
            low = middle
        else:
            high = middle - 1
    trimmed = name[:low].rstrip()
    if not trimmed:
        return _escape(name[:budget])
    if len(_escape(trimmed + "…")) <= budget:
        trimmed += "…"
    return _escape(trimmed)


def build_reply(name: str, stream_url, download_url: str) -> str:
    """Build the HTML reply, keeping the whole message inside the limit."""
    stream_block = REPLY_STREAM + _escape(stream_url) if stream_url else ""
    fixed = len(REPLY_HEAD) + len(stream_block) + len(REPLY_DOWNLOAD) + len(REPLY_TAIL)
    fixed += len(_escape(download_url))
    budget = max(32, MESSAGE_BUDGET - fixed)
    parts = [REPLY_HEAD, _fit_name(name, budget)]
    if stream_block:
        parts.append(stream_block)
    parts.append(REPLY_DOWNLOAD)
    parts.append(_escape(download_url))
    parts.append(REPLY_TAIL)
    text = "".join(parts)
    if len(text) > MAX_MESSAGE_CHARS:  # last resort, should not happen
        text = text[: MAX_MESSAGE_CHARS - 1] + "…"
    return text


def attach_handlers(app: Client) -> None:
    @app.on_message(filters.command("start") & filters.private)
    async def start_handler(client: Client, message: Message):
        await message.reply_text(
            START_TEXT, quote=True, parse_mode=enums.ParseMode.HTML
        )

    @app.on_message(filters.command("help") & filters.private)
    async def help_handler(client: Client, message: Message):
        await message.reply_text(HELP_TEXT, quote=True)

    @app.on_message(
        filters.private
        & filters.incoming
        & (
            filters.video
            | filters.document
            | filters.audio
            | filters.animation
            | filters.voice
            | filters.video_note
            | filters.photo
        )
    )
    async def file_handler(client: Client, message: Message):
        status = await message.reply_text("Storing the file and building the link…", quote=True)
        try:
            stored = await message.copy(chat_id=Var.LOG_CHANNEL)
        except Exception as error:
            logger.exception("Could not store the file in the log channel")
            await status.edit_text(f"Could not store the file: {error}")
            return

        _, name, size, mime = file_attr(stored)
        encoded = encode_id(stored.id)
        download_url = f"{Var.BASE_URL}/dl/{encoded}"
        stream_url = f"{Var.BASE_URL}/stream/{encoded}" if is_video(mime) else None

        reply = build_reply(name, stream_url, download_url)
        await status.edit_text(
            reply, disable_web_page_preview=True, parse_mode=enums.ParseMode.HTML
        )
        logger.info("Link ready for message %s (%s)", stored.id, mime)
