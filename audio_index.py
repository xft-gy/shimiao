"""Index a permitted, separate speech track. Keep media locators out of the catalog."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

import timing

MAX_BYTES = 96 * 1024**2
MAX_SECONDS = 3600


class Pause(Exception):
    """Stop this batch rather than retry an expired or rate-limited response."""


class Skip(Exception):
    """One track is unavailable or unsupported."""


@dataclass(frozen=True, repr=False)
class Track:
    url: str
    size: int
    duration: float


def _permitted_url(value):
    if not isinstance(value, str) or len(value) > 8192 or not value.isascii():
        return False
    if re.search(r"[\x00-\x20\x7f\\]", value):
        return False
    try:
        p = urlsplit(value)
        return bool(
            p.scheme == "https"
            and re.fullmatch(r"[a-z0-9-]+\.douyinvod\.com", p.netloc)
            and p.path.startswith("/")
            and not p.fragment
        )
    except ValueError:
        return False


def select(raw, duration):
    """Only accept a separate authorized audio rendition of the current official work."""
    controls = raw.get("video_control")
    if (
        not isinstance(controls, dict)
        or controls.get("allow_download") is not True
        or controls.get("prevent_download_type")
        or controls.get("prevent_download")
        or raw.get("is_private")
        or raw.get("is_prohibited")
    ):
        return None, "作品未明确允许保存，跳过音轨"
    if not 0 < duration <= MAX_SECONDS:
        return None, "时长未知或超过 60 分钟"
    video = raw.get("video")
    tracks = video.get("bit_rate_audio") if isinstance(video, dict) else None
    options = []
    for entry in tracks if isinstance(tracks, list) else ():
        meta = entry.get("audio_meta") if isinstance(entry, dict) else None
        if not isinstance(meta, dict):
            continue
        size = meta.get("size")
        urls = meta.get("url_list")
        if (
            not isinstance(urls, dict)
            or type(size) is not int
            or not 0 < size <= MAX_BYTES
            or meta.get("is_encrypted")
            or meta.get("drm")
        ):
            continue
        url = urls.get("main_url")
        if _permitted_url(url):
            options.append(Track(url, size, duration))
    if not options:
        return None, "没有可用的独立音轨"
    return min(options, key=lambda x: x.size), ""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read(track, dest, stop):
    if not _permitted_url(track.url) or not 0 < track.size <= MAX_BYTES:
        raise Skip
    if stop():
        raise InterruptedError
    # No session cookies, user-provided URLs, redirects, or fallback to video.
    req = Request(track.url, headers={"Referer": "https://www.douyin.com/"})
    deadline = time.monotonic() + 180
    try:
        with build_opener(NoRedirect()).open(req, timeout=15) as response:
            if response.status != 200:
                raise Skip
            declared = response.headers.get("Content-Length")
            if declared is not None and int(declared) != track.size:
                raise Skip
            n = 0
            with dest.open("xb") as out:
                while True:
                    if stop():
                        raise InterruptedError
                    if time.monotonic() > deadline:
                        raise Skip
                    buf = response.read(128 * 1024)
                    if not buf:
                        break
                    if n == 0 and buf[4:8] != b"ftyp":
                        raise Skip
                    n += len(buf)
                    if n > track.size:
                        raise Skip
                    out.write(buf)
            if n != track.size:
                raise Skip
    except HTTPError as exc:
        exc.close()
        if exc.code in (401, 403, 429):
            raise Pause from None
        raise Skip from None


def process(track, progress, stop):
    """Remove the temporary file on success, failure and cancellation."""
    with TemporaryDirectory(prefix="shimiao-") as folder:
        path = Path(folder) / "speech.m4a"
        _read(track, path, stop)
        if stop():
            raise InterruptedError
        rows = timing.transcribe(path, progress, audio_only=True)
    return [r for r in rows if 0 <= r["start"] < r["end"] <= track.duration + 1]
