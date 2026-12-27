# Changes against upstream

Forked from AnikethJana/Telegram-Download-Link-Generator at commit d28148a7.

## Kept
- `StreamBot/bot.py` handler shape (store in log channel, reply with a link)
- Pyrogram media-session streaming in 1 MB chunks (`streamer.py`, from `utils/custom_dl.py`)
- HTTP range support and id obfuscation (`links.py`, from `utils/utils.py`)
- Dockerfile layout and the MIT licence

## Rewritten
- `StreamBot/config.py`: only the variables this bot uses
- `StreamBot/streaming.py`: one code path for `/stream` and `/dl`, no bandwidth counter
- `StreamBot/__main__.py`: client plus aiohttp app, nothing else

## Deleted
- `StreamBot/session_generator/` (web login, Telegram widget, phone/2FA, encrypted sessions, proxy manager)
- `StreamBot/utils/shortner.py` and every call to it
- `StreamBot/web/web.py` (replaced by `streaming.py`)
- `StreamBot/database/` (MongoDB users, sessions, bandwidth)
- `StreamBot/security/` (IP and per-user rate limits)
- `StreamBot/utils/` except the pieces folded into `links.py` and `streamer.py`
- `docs/`, `mkdocs.yml`, `render.yaml`, the docs GitHub workflow

## Behaviour changes
- Links are never shortened and never gated behind ads.
- No "Play Video" button pointing at an external player page; the reply is the plain URL.
- No force-subscribe, no daily link limit, no monthly bandwidth cap.
- Links do not expire by default (`LINK_EXPIRY_SECONDS=0`).
- No database is required.
