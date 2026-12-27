"""Configuration for the SubSpeak Telegram stream bot.

Only the variables the bot actually needs are read here. Everything else the
upstream project supported (MongoDB, shortener, session generator, force
subscribe, worker bots, video frontend) has been removed.
"""

import os
from logging import getLogger

logger = getLogger(__name__)


def _env(name, default=None, required=False, cast=str):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        raw = default
    if required and (raw is None or raw == ""):
        raise SystemExit(f"Missing required environment variable: {name}")
    if raw is None or raw == "":
        return default
    if cast is bool:
        return str(raw).strip().lower() in ("1", "true", "yes", "on")
    try:
        return cast(raw)
    except (TypeError, ValueError):
        raise SystemExit(f"Invalid value for {name}: {raw!r}")


class Var:
    # Telegram credentials (my.telegram.org)
    API_ID = _env("API_ID", required=True, cast=int)
    API_HASH = _env("API_HASH", required=True)
    BOT_TOKEN = _env("BOT_TOKEN", required=True)

    # Private channel the bot forwards uploads into. The bot must be an admin
    # there. Streaming reads the file back out of this channel.
    LOG_CHANNEL = _env("LOG_CHANNEL", required=True, cast=int)

    # Public https address of this service, used to build every link.
    # Koyeb injects KOYEB_PUBLIC_DOMAIN for the running service, so prefer it
    # over a hand-set BASE_URL: it cannot go stale when the domain changes.
    _koyeb_domain = _env("KOYEB_PUBLIC_DOMAIN", default=None)
    if _koyeb_domain:
        BASE_URL = f"https://{_koyeb_domain}".rstrip("/")
        BASE_URL_SOURCE = "KOYEB_PUBLIC_DOMAIN"
    else:
        BASE_URL = _env("BASE_URL", required=True).rstrip("/")
        BASE_URL_SOURCE = "BASE_URL"

    # Web server
    PORT = _env("PORT", 8080, cast=int)
    BIND_ADDRESS = _env("BIND_ADDRESS", "0.0.0.0")

    # Seconds a generated link stays valid. 0 or less means never expire.
    LINK_EXPIRY_SECONDS = _env("LINK_EXPIRY_SECONDS", 0, cast=int)

    # Pyrogram
    SESSION_NAME = _env("SESSION_NAME", "SubSpeakTgBot")
    PYROGRAM_WORKERS = _env("PYROGRAM_WORKERS", 4, cast=int)

    # Largest range a single response will serve, in bytes. Clients that ask for
    # more get the first slice; they can request the rest afterwards.
    MAX_RANGE_BYTES = _env("MAX_RANGE_BYTES", 50 * 1024 * 1024, cast=int)

    # 1 MiB is what Telegram serves per GetFile call.
    CHUNK_SIZE = 1024 * 1024

    # Binaries used to read subtitle tracks out of a video container.
    FFMPEG_BIN = _env("FFMPEG_BIN", "ffmpeg")
    FFPROBE_BIN = _env("FFPROBE_BIN", "ffprobe")

    # How long one subtitle extraction may run before it is killed. Reading a
    # large file back out of Telegram on the free instance is slow but steady.
    SUBS_TIMEOUT_SECONDS = _env("SUBS_TIMEOUT_SECONDS", 900, cast=int)

    # Warm the subtitle cache in the background, but only once the video
    # traffic has been quiet for a while: extraction and streaming share the
    # same tenth of a CPU.
    SUBS_PREFETCH = _env("SUBS_PREFETCH", True, cast=bool)
    SUBS_PREFETCH_IDLE = _env("SUBS_PREFETCH_IDLE_SECONDS", 45, cast=int)
