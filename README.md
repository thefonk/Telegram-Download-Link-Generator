# SubSpeak Telegram stream bot

A cut-down fork of [AnikethJana/Telegram-Download-Link-Generator](https://github.com/AnikethJana/Telegram-Download-Link-Generator) with one job:

> Send the bot a video on Telegram. It replies with a direct HTTP link that plays in SubSpeak, or in any video player.

Nothing else. No shortener, no ads, no force-subscribe, no session generator, no database.

## What was removed from the upstream project

| Removed | Why |
| --- | --- |
| GPLinks / AdLinkFly shortener | It wrapped every link in an ad-gated redirect. |
| Video frontend page (`VIDEO_FRONTEND_URL`) | External ad page that wrapped the stream URL. The link is now plain. |
| Session generator (`/session`, Telegram login widget, phone/2FA login, encrypted session storage) | Streams private channels through a user's own Telegram account. Not needed here. |
| MongoDB | Only held the broadcast user list, encrypted sessions and the monthly bandwidth counter. |
| Force-subscribe gate, admin broadcast, worker-bot pool, per-user link limits, monthly bandwidth cap, IP rate limits | Not needed for one user sending videos. |
| mkdocs site, render.yaml, docs/ | Documentation for the upstream project. |

Kept: the log-channel design, Pyrogram media-session streaming in 1 MB chunks, HTTP range support (seeking), and the id obfuscation.

## How it works

1. You send a video to the bot.
2. The bot copies the message into `LOG_CHANNEL`, a private channel where the bot is admin.
3. It replies with `BASE_URL/stream/<id>` (video) and `BASE_URL/dl/<id>` (download).
4. A player opens that URL. The service pulls the file from Telegram over MTProto and writes the bytes straight to the HTTP response. Seeking works because range requests are served from the requested byte offset.

The bytes travel Telegram, then this server, then the player, so the server carries the bandwidth.

## Environment

| Variable | Required | Default | Meaning |
| --- | --- | --- | --- |
| `API_ID` | yes | | From my.telegram.org |
| `API_HASH` | yes | | From my.telegram.org |
| `BOT_TOKEN` | yes | | From @BotFather |
| `LOG_CHANNEL` | yes | | Numeric id of the private storage channel, e.g. `-1001234567890`. The bot must be an admin there. |
| `BASE_URL` | yes | | Public https address of this service, no trailing slash |
| `PORT` | no | `8080` | Listen port |
| `BIND_ADDRESS` | no | `0.0.0.0` | Listen address |
| `LINK_EXPIRY_SECONDS` | no | `0` | `0` means links never expire |
| `MAX_RANGE_BYTES` | no | `52428800` | Largest slice served per range request |
| `PYROGRAM_WORKERS` | no | `4` | Pyrogram worker threads |
| `SESSION_NAME` | no | `SubSpeakTgBot` | In-memory session name |

## Run

```bash
docker build -t subspeak-tgdl .
docker run --rm -p 8080:8080 \
  -e API_ID=... -e API_HASH=... -e BOT_TOKEN=... \
  -e LOG_CHANNEL=-100... -e BASE_URL=https://your-service.example \
  subspeak-tgdl
```

Health check: `GET /health`.

## Limits worth knowing

- A bot account can handle files up to 2 GB, Telegram's own limit.
- One small instance streams one viewer comfortably; concurrent viewers share the same CPU and bandwidth.
- If the host sleeps when idle, the first request after a quiet period pays a cold start.

## Licence

MIT, same as upstream.
