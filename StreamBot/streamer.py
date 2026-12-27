"""Byte-level reader for a Telegram file, used by the HTTP streaming routes.

Adapted from the upstream project's ByteStreamer (itself derived from
WebStreamer). It keeps a media session per data centre and yields chunks that
the web layer writes straight to the client.
"""

import asyncio
import logging
from typing import AsyncGenerator

from pyrogram import Client, raw, utils
from pyrogram.errors import AuthBytesInvalid
from pyrogram.file_id import FileId, FileType, ThumbnailSource
from pyrogram.raw.types.messages import Messages
from pyrogram.session import Auth, Session

from .config import Var
from .links import media_of

logger = logging.getLogger(__name__)


async def get_file_ids(client: Client, chat_id: int, message_id: int) -> FileId:
    """Resolve a message into a decoded FileId carrying size, mime and name."""
    message = await client.get_messages(chat_id, message_id)
    if message is None or message.empty:
        raise FileNotFoundError(f"Message {message_id} not found")
    media = media_of(message)
    if media is None:
        raise FileNotFoundError(f"Message {message_id} has no media")

    file_id = FileId.decode(media.file_id)
    file_id.file_size = getattr(media, "file_size", 0) or 0
    file_id.mime_type = getattr(media, "mime_type", "") or ""
    file_id.file_name = getattr(media, "file_name", "") or ""
    file_id.unique_id = getattr(media, "file_unique_id", "") or ""
    return file_id


class ByteStreamer:
    """Holds per-client file id cache and media sessions."""

    def __init__(self, client: Client):
        self.client = client
        self.cached_file_ids: dict[int, FileId] = {}
        self.clean_timer = 30 * 60

    async def get_file_properties(self, message_id: int) -> FileId:
        if message_id not in self.cached_file_ids:
            self.cached_file_ids[message_id] = await get_file_ids(
                self.client, Var.LOG_CHANNEL, message_id
            )
        return self.cached_file_ids[message_id]

    async def generate_media_session(self, client: Client, file_id: FileId) -> Session:
        target_dc = file_id.dc_id
        if target_dc in client.media_sessions:
            return client.media_sessions[target_dc]

        storage_dc = await client.storage.dc_id()
        test_mode = await client.storage.test_mode()
        needs_auth_transfer = target_dc != storage_dc

        if needs_auth_transfer:
            auth_key = await Auth(client, target_dc, test_mode).create()
            session = Session(client, target_dc, auth_key, test_mode, is_media=True)
            await session.start()
            ok = False
            for _ in range(6):
                exported = await client.invoke(
                    raw.functions.auth.ExportAuthorization(dc_id=target_dc)
                )
                try:
                    await session.invoke(
                        raw.functions.auth.ImportAuthorization(
                            id=exported.id, bytes=exported.bytes
                        )
                    )
                    ok = True
                    break
                except AuthBytesInvalid:
                    continue
            if not ok:
                await session.stop()
                raise AuthBytesInvalid
        else:
            auth_key = await client.storage.auth_key()
            session = Session(client, target_dc, auth_key, test_mode, is_media=True)
            await session.start()

        client.media_sessions[target_dc] = session
        return session

    @staticmethod
    async def get_location(file_id: FileId):
        kind = file_id.file_type
        if kind == FileType.PHOTO:
            return raw.types.InputPhotoFileLocation(
                id=file_id.media_id,
                access_hash=file_id.access_hash,
                file_reference=file_id.file_reference,
                thumb_size=file_id.thumbnail_size,
            )
        if kind == FileType.CHAT_PHOTO:
            chat_id = file_id.chat_id
            access_hash = file_id.chat_access_hash
            if chat_id > 0:
                peer = raw.types.InputPeerUser(
                    user_id=chat_id, access_hash=access_hash
                )
            elif access_hash == 0:
                peer = raw.types.InputPeerChat(chat_id=-chat_id)
            else:
                peer = raw.types.InputPeerChannel(
                    channel_id=utils.get_channel_id(chat_id),
                    access_hash=access_hash,
                )
            return raw.types.InputPeerPhotoFileLocation(
                peer=peer,
                volume_id=file_id.volume_id,
                local_id=file_id.local_id,
                big=file_id.thumbnail_source == ThumbnailSource.CHAT_PHOTO_BIG,
            )
        return raw.types.InputDocumentFileLocation(
            id=file_id.media_id,
            access_hash=file_id.access_hash,
            file_reference=file_id.file_reference,
            thumb_size=file_id.thumbnail_size,
        )

    async def stream(
        self, file_id: FileId, offset: int, limit: int
    ) -> AsyncGenerator[bytes, None]:
        """Yield up to `limit` bytes starting at an aligned `offset`.

        Telegram's upload.getFile rejects a call unless the offset is a
        multiple of the limit, and the limit is a power of two up to 1 MiB.
        So the offset must already be 1 MiB aligned (the caller aligns it and
        skips the leading bytes), and every chunk here asks for a full MiB.
        """
        session = await self.generate_media_session(self.client, file_id)
        location = await self.get_location(file_id)
        chunk_size = Var.CHUNK_SIZE
        sent = 0

        while sent < limit:
            result = await session.invoke(
                raw.functions.upload.GetFile(
                    location=location, offset=offset, limit=chunk_size
                )
            )
            data = getattr(result, "bytes", b"")
            if not data:
                break
            yield data
            sent += len(data)
            offset += len(data)
            if len(data) < chunk_size:
                break


async def wait_for_client(client: Client, timeout: float = 30) -> None:
    """Give Pyrogram a moment to finish connecting before a stream starts."""
    if not client.is_connected:
        deadline = asyncio.get_event_loop().time() + timeout
        while not client.is_connected:
            if asyncio.get_event_loop().time() > deadline:
                raise TimeoutError("Telegram client not connected")
            await asyncio.sleep(0.2)
