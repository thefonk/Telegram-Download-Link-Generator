"""Telegram side: take a video, store it in the log channel, answer with a link."""

import logging

from pyrogram import Client, filters
from pyrogram.types import Message

from .config import Var
from .links import encode_id, file_attr, human_size, is_video

logger = logging.getLogger(__name__)

START_TEXT = (
    "Send me a video and I will reply with a direct streaming link you can "
    "paste into SubSpeak.\n\n"
    "The link plays from this server, with seeking support, so it works in any "
    "player that understands HTTP range requests."
)

HELP_TEXT = (
    "How it works\n"
    "1. Send a video here.\n"
    "2. I store it and reply with a link.\n"
    "3. Paste that link into SubSpeak, or open it in any video player.\n\n"
    "Seeking works. A link never expires unless the server sets an expiry."
)


def attach_handlers(app: Client) -> None:
    @app.on_message(filters.command("start") & filters.private)
    async def start_handler(client: Client, message: Message):
        await message.reply_text(START_TEXT, quote=True)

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

        lines = [f"**{name}**", human_size(size), ""]
        if is_video(mime):
            lines.append(f"Stream: {Var.BASE_URL}/stream/{encoded}")
        lines.append(f"Download: {download_url}")

        await status.edit_text("\n".join(lines), disable_web_page_preview=True)
        logger.info("Link ready for message %s (%s)", stored.id, mime)
