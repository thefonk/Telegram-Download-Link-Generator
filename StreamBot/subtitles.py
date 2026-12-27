"""Embedded subtitle tracks: detect them, extract them, serve them as SRT.

A video posted to the bot can carry subtitle tracks inside its container. When
it does, the reply gets one link per text track, so a user whose app fails to
read the embedded subtitles can paste the link and import the file by hand.

The link is built from the stored message id and the track index only, so it
keeps working after a restart: extraction is deterministic and simply runs
again if the process no longer remembers the result.

Extraction reads the stored file back through this service's own /dl route,
which is how the video is already served, so nothing new has to be reachable
from outside and no copy of the video is kept on disk.
"""

import asyncio
import html
import logging
import re
import shutil
import time
from dataclasses import dataclass
from typing import Optional

from .config import Var
from .links import encode_id, is_video

logger = logging.getLogger(__name__)

# Codecs whose payload is text. Anything not listed here is treated as
# unextractable, which is the safe side: a broken SRT is worse than no link.
TEXT_CODECS = {
    "subrip",
    "srt",
    "ass",
    "ssa",
    "mov_text",
    "webvtt",
    "text",
    "microdvd",
    "subviewer",
    "subviewer1",
    "jacosub",
    "sami",
    "realtext",
    "mpl2",
    "pjs",
    "vplayer",
    "stl",
    "scc",
}

# Named here so the reply can say what the tracks are instead of just failing.
IMAGE_CODECS = {
    "hdmv_pgs_subtitle",
    "dvd_subtitle",
    "dvb_subtitle",
    "xsub",
    "dvb_teletext",
}

# ISO 639-2 (what containers usually carry) to a name a person reads out loud.
LANGUAGE_NAMES = {
    "eng": "English",
    "en": "English",
    "hin": "Hindi",
    "hi": "Hindi",
    "jpn": "Japanese",
    "ja": "Japanese",
    "tam": "Tamil",
    "tel": "Telugu",
    "ben": "Bengali",
    "mar": "Marathi",
    "guj": "Gujarati",
    "kan": "Kannada",
    "mal": "Malayalam",
    "pun": "Punjabi",
    "pan": "Punjabi",
    "urd": "Urdu",
    "nep": "Nepali",
    "sin": "Sinhala",
    "ara": "Arabic",
    "per": "Persian",
    "fas": "Persian",
    "tur": "Turkish",
    "rus": "Russian",
    "ukr": "Ukrainian",
    "spa": "Spanish",
    "fre": "French",
    "fra": "French",
    "ger": "German",
    "deu": "German",
    "ita": "Italian",
    "por": "Portuguese",
    "dut": "Dutch",
    "nld": "Dutch",
    "pol": "Polish",
    "swe": "Swedish",
    "nor": "Norwegian",
    "dan": "Danish",
    "fin": "Finnish",
    "cze": "Czech",
    "ces": "Czech",
    "slo": "Slovak",
    "slk": "Slovak",
    "hun": "Hungarian",
    "rum": "Romanian",
    "ron": "Romanian",
    "gre": "Greek",
    "ell": "Greek",
    "bul": "Bulgarian",
    "srp": "Serbian",
    "hrv": "Croatian",
    "bos": "Bosnian",
    "slv": "Slovenian",
    "alb": "Albanian",
    "sqi": "Albanian",
    "mac": "Macedonian",
    "mkd": "Macedonian",
    "heb": "Hebrew",
    "tha": "Thai",
    "vie": "Vietnamese",
    "ind": "Indonesian",
    "may": "Malay",
    "msa": "Malay",
    "fil": "Filipino",
    "tgl": "Tagalog",
    "chi": "Chinese",
    "zho": "Chinese",
    "kor": "Korean",
    "geo": "Georgian",
    "kat": "Georgian",
    "arm": "Armenian",
    "hye": "Armenian",
    "aze": "Azerbaijani",
    "kaz": "Kazakh",
    "uzb": "Uzbek",
    "mon": "Mongolian",
    "swa": "Swahili",
    "amh": "Amharic",
    "khm": "Khmer",
    "lao": "Lao",
    "bur": "Burmese",
    "mya": "Burmese",
    "tib": "Tibetan",
    "bod": "Tibetan",
}

# Languages put first in the reply when the file has several.
LANGUAGE_PRIORITY = {"eng": 0, "en": 0, "hin": 1, "hi": 1}

# Extensions worth probing even when Telegram labels the file generically.
VIDEO_EXTENSIONS = {
    ".mkv",
    ".mp4",
    ".m4v",
    ".mov",
    ".avi",
    ".webm",
    ".ts",
    ".m2ts",
    ".mpg",
    ".mpeg",
    ".ogv",
    ".wmv",
    ".flv",
}


def looks_like_video(name: str, mime: str) -> bool:
    """True when the container is one that could hold subtitle tracks."""
    if is_video(mime):
        return True
    lowered = (name or "").lower()
    return any(lowered.endswith(ext) for ext in VIDEO_EXTENSIONS)


@dataclass(frozen=True)
class Track:
    index: int
    codec: str
    language: str
    title: str
    default: bool
    forced: bool

    @property
    def text(self) -> bool:
        return self.codec.lower() in TEXT_CODECS

    @property
    def language_name(self) -> str:
        code = (self.language or "").lower()
        if not code or code in ("und", "unk", "zxx", "mis"):
            return ""
        return LANGUAGE_NAMES.get(code, code.upper())


# ---- SRT clean-up ----------------------------------------------------------
# Converting an ASS track to SRT keeps its override blocks and the HTML the
# original styles used. The app reads subtitles aloud, so tags left in the text
# would be spoken. Strip them, then drop cues that say nothing.

_ASS_OVERRIDE = re.compile(r"\{[^{}]{0,300}\}")
_HTML_TAG = re.compile(r"<[^<>]{0,300}>")
_SPEAKABLE = re.compile(r"[0-9A-Za-z\u00c0-\u024f\u0900-\u0dff\u0e00-\u0eff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")


def clean_srt(raw: bytes) -> bytes:
    """Turn ffmpeg's SRT output into plain readable cues."""
    text = raw.decode("utf-8", errors="replace").lstrip("\ufeff")
    blocks = re.split(r"\r?\n\s*\r?\n", text.strip())
    cues = []
    for block in blocks:
        lines = block.splitlines()
        position = 0
        while position < len(lines) and "-->" not in lines[position]:
            position += 1
        if position >= len(lines):
            continue
        timing = lines[position].strip()
        if "-->" not in timing:
            continue
        body = "\n".join(lines[position + 1:])
        body = _ASS_OVERRIDE.sub("", body)
        body = _HTML_TAG.sub("", body)
        body = html.unescape(body)
        cleaned = []
        for line in body.splitlines():
            line = re.sub(r"[ \t\u00a0]+", " ", line).strip()
            if line:
                cleaned.append(line)
        body = "\n".join(cleaned)
        if not body or not _SPEAKABLE.search(body):
            continue
        cues.append(f"{len(cues) + 1}\n{timing}\n{body}")
    if not cues:
        return b""
    return ("\n\n".join(cues) + "\n").encode("utf-8")


def order_tracks(tracks) -> list:
    """Default/forced English or Hindi first, then the rest in file order."""
    def key(track: Track):
        return (
            LANGUAGE_PRIORITY.get((track.language or "").lower(), 2),
            0 if (track.default or track.forced) else 1,
            track.index,
        )

    return sorted(tracks, key=key)


def labels_for(tracks) -> dict:
    """A short, distinct name per track for the reply."""
    counts = {}
    for track in tracks:
        base = track.language_name or "Subtitles"
        counts[base] = counts.get(base, 0) + 1
    labels = {}
    seen = {}
    for track in tracks:
        base = track.language_name or "Subtitles"
        if counts[base] > 1:
            if track.title and track.title.strip().lower() not in (base.lower(), track.language.lower()):
                label = f"{base} ({track.title.strip()})"
            else:
                seen[base] = seen.get(base, 0) + 1
                label = f"{base} {seen[base]}"
        else:
            label = base
        if track.forced:
            label += " forced"
        labels[track.index] = label
    return labels


class Activity:
    """Tracks when the service last served video, so warming up can wait."""

    def __init__(self):
        self.last = 0.0

    def touch(self) -> None:
        self.last = time.monotonic()

    def idle_seconds(self) -> float:
        if not self.last:
            return float("inf")
        return time.monotonic() - self.last


class SubtitleService:
    """Probe, extract and remember subtitle tracks for stored videos."""

    PROBE_TTL = 3600.0
    CACHE_BYTES = 8 * 1024 * 1024

    def __init__(self, activity: Optional[Activity] = None):
        self.activity = activity or Activity()
        self._tracks: dict[int, tuple[float, list]] = {}
        self._srt: dict[tuple[int, int], bytes] = {}
        self._jobs: dict[tuple[int, int], asyncio.Task] = {}
        self._semaphore = asyncio.Semaphore(1)
        self._local_base = f"http://127.0.0.1:{Var.PORT}"

    # -- availability -------------------------------------------------------
    @staticmethod
    def available() -> bool:
        return bool(shutil.which(Var.FFMPEG_BIN) and shutil.which(Var.FFPROBE_BIN))

    # -- probing ------------------------------------------------------------
    def _url(self, encoded: str) -> str:
        return f"{self._local_base}/dl/{encoded}"

    async def tracks(self, encoded: str, message_id: int) -> list:
        hit = self._tracks.get(message_id)
        if hit is not None and (time.monotonic() - hit[0]) < self.PROBE_TTL:
            return hit[1]
        found = await self._probe(self._url(encoded))
        self._tracks[message_id] = (time.monotonic(), found)
        while len(self._tracks) > 512:
            self._tracks.pop(next(iter(self._tracks)))
        return found

    async def _probe(self, url: str) -> list:
        if not self.available():
            logger.warning("ffprobe is not installed; cannot look for subtitles")
            return []
        args = [
            Var.FFPROBE_BIN,
            "-v", "error",
            "-print_format", "json",
            "-show_streams",
            "-rw_timeout", "20000000",
            url,
        ]
        code, out, err = await _run(args, timeout=30)
        if code != 0:
            logger.warning("ffprobe failed (%s): %s", code, err.decode("utf-8", "replace")[:300])
            return []
        import json

        try:
            data = json.loads(out.decode("utf-8", "replace") or "{}")
        except ValueError:
            logger.warning("ffprobe returned unreadable JSON")
            return []
        tracks = []
        for stream in data.get("streams") or []:
            if (stream.get("codec_type") or "").lower() != "subtitle":
                continue
            tags = {str(k).lower(): str(v) for k, v in (stream.get("tags") or {}).items()}
            disposition = stream.get("disposition") or {}
            tracks.append(
                Track(
                    index=int(stream.get("index", 0)),
                    codec=str(stream.get("codec_name") or ""),
                    language=tags.get("language", ""),
                    title=tags.get("title", ""),
                    default=bool(disposition.get("default")),
                    forced=bool(disposition.get("forced")),
                )
            )
        logger.info("Probe found %s subtitle track(s) for %s", len(tracks), url)
        return order_tracks(tracks)

    # -- extraction ---------------------------------------------------------
    def cached(self, message_id: int, index: int):
        return self._srt.get((message_id, index))

    async def srt(self, encoded: str, message_id: int, index: int) -> bytes:
        key = (message_id, index)
        ready = self._srt.get(key)
        if ready is not None:
            return ready
        job = self._jobs.get(key)
        if job is None:
            job = asyncio.ensure_future(self._extract(encoded, message_id, index))
            self._jobs[key] = job
            job.add_done_callback(lambda _done, k=key: self._jobs.pop(k, None))
        return await asyncio.shield(job)

    async def _extract(self, encoded: str, message_id: int, index: int) -> bytes:
        url = self._url(encoded)
        async with self._semaphore:
            ready = self._srt.get((message_id, index))
            if ready is not None:
                return ready
            if not self.available():
                raise RuntimeError("ffmpeg is not installed on the server")
            args = [
                Var.FFMPEG_BIN,
                "-nostdin",
                "-v", "error",
                "-rw_timeout", "30000000",
                "-i", url,
                "-map", f"0:{index}",
                "-c:s", "srt",
                "-f", "srt",
                "-",
            ]
            started = time.monotonic()
            code, out, err = await _run(args, timeout=Var.SUBS_TIMEOUT_SECONDS)
            elapsed = time.monotonic() - started
            if code != 0:
                detail = err.decode("utf-8", "replace").strip().splitlines()
                raise RuntimeError(detail[-1] if detail else f"ffmpeg exited {code}")
            data = clean_srt(out)
            if not data:
                raise RuntimeError("that subtitle track came out empty")
            self._remember(message_id, index, data)
            logger.info(
                "Extracted %s bytes of subtitles from message %s track %s in %.1fs",
                len(data), message_id, index, elapsed,
            )
            return data

    def _remember(self, message_id: int, index: int, data: bytes) -> None:
        self._srt[(message_id, index)] = data
        total = sum(len(value) for value in self._srt.values())
        while total > self.CACHE_BYTES and len(self._srt) > 1:
            old = next(iter(self._srt))
            total -= len(self._srt.pop(old))

    # -- warming ------------------------------------------------------------
    def prefetch(self, encoded: str, message_id: int, tracks) -> None:
        """Extract in the background, but only once video traffic has paused.

        Extraction reads the whole file back through this same box, and the
        free instance has one tenth of a CPU. Doing it while somebody is
        watching would cause exactly the stutter the streamer was fixed for,
        so it waits for a quiet moment instead.
        """
        if not Var.SUBS_PREFETCH or not tracks:
            return
        for track in tracks:
            if track.text:
                asyncio.ensure_future(self._warm(encoded, message_id, track.index))

    async def _warm(self, encoded: str, message_id: int, index: int) -> None:
        deadline = time.monotonic() + 600
        while self.activity.idle_seconds() < Var.SUBS_PREFETCH_IDLE:
            if time.monotonic() > deadline:
                return
            await asyncio.sleep(5)
        if self.cached(message_id, index) is not None:
            return
        try:
            await self.srt(encoded, message_id, index)
        except Exception as error:  # noqa: BLE001 - warming must never raise
            logger.warning("Background subtitle extraction failed for %s/%s: %s", message_id, index, error)


async def _run(args, timeout: float):
    """Run a command, kill it on timeout, return (code, stdout, stderr)."""
    process = await asyncio.create_subprocess_exec(
        *args,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
    except asyncio.TimeoutError:
        process.kill()
        await process.wait()
        raise RuntimeError("reading the subtitles took too long")
    return process.returncode, out, err


def subtitle_links(base_url: str, encoded: str, tracks) -> list:
    """(label, url) for each text track, in the order they should be shown."""
    ordered = order_tracks(tracks)
    labels = labels_for(ordered)
    links = []
    for track in ordered:
        if not track.text:
            continue
        links.append((labels.get(track.index, "Subtitles"), f"{base_url}/subs/{encoded}/{track.index}"))
    return links


def image_note(tracks) -> Optional[str]:
    """A plain sentence when the only subtitles are pictures, else None."""
    if not tracks:
        return None
    if any(track.text for track in tracks):
        return None
    codec = (tracks[0].codec or "").lower()
    if codec in IMAGE_CODECS or codec:
        return "The subtitles in this video are pictures, not text, so they cannot be extracted."
    return "The subtitles in this video cannot be extracted."


def encode_for(message_id: int) -> str:
    return encode_id(message_id)
