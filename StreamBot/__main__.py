"""Entry point: start the Telegram client, then serve the streaming routes."""

import logging
import sys

from aiohttp import web
from pyrogram import Client

from .bot import attach_handlers
from .config import Var
from .streamer import ByteStreamer
from .streaming import download_route, health_route, stream_route

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logging.getLogger("pyrogram").setLevel(logging.WARNING)
logger = logging.getLogger("subspeak")


def build_app(client: Client) -> web.Application:
    app = web.Application()
    app["client"] = client
    app["streamer"] = ByteStreamer(client)
    app.router.add_get("/stream/{encoded_id_str}", stream_route)
    app.router.add_get("/dl/{encoded_id_str}", download_route)
    app.router.add_get("/health", health_route)
    app.router.add_get("/", health_route)
    return app


async def main() -> None:
    logger.info("Starting SubSpeak stream bot against %s (from %s)", Var.BASE_URL, Var.BASE_URL_SOURCE)

    client = Client(
        name=Var.SESSION_NAME,
        api_id=Var.API_ID,
        api_hash=Var.API_HASH,
        bot_token=Var.BOT_TOKEN,
        in_memory=True,
        workers=Var.PYROGRAM_WORKERS,
    )

    await client.start()
    me = await client.get_me()
    client.me = me
    logger.info("Bot online as @%s", me.username)

    attach_handlers(client)

    app = build_app(client)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, Var.BIND_ADDRESS, Var.PORT)
    await site.start()
    logger.info("Listening on %s:%s", Var.BIND_ADDRESS, Var.PORT)

    try:
        await __import__("asyncio").Event().wait()
    finally:
        await client.stop()
        await runner.cleanup()


if __name__ == "__main__":
    import asyncio

    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Stopped.")
