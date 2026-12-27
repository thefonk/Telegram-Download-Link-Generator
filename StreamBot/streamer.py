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
        self._block_cache: dict[tuple[int, int], bytes] = {}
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



    # ---- block cache -------------------------------------------------------
    # Sequential players ask for the same bytes over and over in small ranges.
    # Keep the last few MiB of each file in RAM so those requests cost a dict
    # lookup instead of a Telegram round trip plus an AES pass.
    BLOCK_CACHE_BYTES = 8 * 1024 * 1024

    def _cache_get(self, message_id: int, offset: int, size: int):
        block = self._block_cache.get((message_id, offset))
        if block is not None and len(block) >= size:
            return block[:size]
        return None

    def _cache_put(self, message_id: int, offset: int, block: bytes) -> None:
        key = (message_id, offset)
        self._block_cache.pop(key, None)
        self._block_cache[key] = block
        total = sum(len(b) for b in self._block_cache.values())
        while total > self.BLOCK_CACHE_BYTES and len(self._block_cache) > 1:
            old_key, old_block = next(iter(self._block_cache.items()))
            del self._block_cache[old_key]
            total -= len(old_block)

    @staticmethod
    def read_size_for(length: int) -> int:
        """Largest power of two <= 1 MiB that covers `length` (min 64 KiB).

        Telegram accepts any power of two up to 1 MiB as the limit, provided
        the offset is a multiple of it. Matching the read to the request keeps
        a 64 KB range from decrypting a whole MiB.
        """
        size = 64 * 1024
        while size < length and size < Var.CHUNK_SIZE:
            size *= 2
        return min(size, Var.CHUNK_SIZE)

    async def read_block(self, file_id: FileId, offset: int, size: int) -> bytes:
        """Return `size` bytes at an aligned `offset`, from cache if possible."""
        message_id = self._cache_key(file_id)
        cached = self._cache_get(message_id, offset, size)
        if cached is not None:
            return cached
        session = await self.generate_media_session(self.client, file_id)
        location = await self.get_location(file_id)
        result = await session.invoke(
            raw.functions.upload.GetFile(
                location=location, offset=offset, limit=size
            )
        )
        data = getattr(result, "bytes", b"") or b""
        if data:
            self._cache_put(message_id, offset, data)
        return data

    @staticmethod
    def _cache_key(file_id: FileId) -> int:
        return int(getattr(file_id, "media_id", 0) or id(file_id))

async def wait_for_client(client: Client, timeout: float = 30) -> None:
    """Give Pyrogram a moment to finish connecting before a stream starts."""
    if not client.is_connected:
        deadline = asyncio.get_event_loop().time() + timeout
        while not client.is_connected:
            if asyncio.get_event_loop().time() > deadline:
                raise TimeoutError("Telegram client not connected")
            await asyncio.sleep(0.2)
