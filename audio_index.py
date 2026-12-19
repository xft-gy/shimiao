"""Index speech only from explicitly permitted sources. Keep media locators out of the catalog."""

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
MAX_COMBINED_BYTES = 256 * 1024**2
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
    combined: bool = False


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


_BLOCKED = re.compile(
    r"(?:^|_)(?:private|secret|prohibited|forbidden|pay|paid|payment|paywall|charge|"
    r"drm|encrypt|encrypted|encryption|cipher|prevent_download|disable_download|"
    r"forbid_download|download_forbidden|download_disabled|no_download|ban_download|"
    r"download_banned|download_restricted|need_purchase|vip_only|need_vip)(?:_|$)"
)


# Empty platform defaults carry no purchase or entitlement information.
_EMPTY_PAYMENT = {
    "entertainment_video_paid_way": {
        "enable_use_new_ent_data": False,
        "paid_type": 0,
        "paid_ways": [],
    },
    "series_paid_info": {"item_price": 0, "series_paid_status": 0},
}


def _restricted(obj, depth=0):
    # Fail closed on contradictory information, including nested rendition flags.
    if depth > 24:
        return True
    if isinstance(obj, list):
        return any(_restricted(value, depth + 1) for value in obj)
    if not isinstance(obj, dict):
        return False
    for key, value in obj.items():
        name = re.sub(r"([a-z])([A-Z])", r"\1_\2", str(key)).lower()
        if (
            name in ("allow_download", "can_download", "download_allowed")
            and value is not True
        ):
            return True
        if name in _EMPTY_PAYMENT and value == _EMPTY_PAYMENT[name]:
            continue
        if _BLOCKED.search(name) and value and value not in ("0", "false"):
            return True
        if isinstance(value, (dict, list)) and _restricted(value, depth + 1):
            return True
    return False


def _mp4(entry, field, duration):
    if not isinstance(entry, dict):
        return None
    addr = entry.get(field)
    if not isinstance(addr, dict):
        return None
    if entry.get("format") != "mp4" and not (
        field == "download_addr" and addr.get("format") == "mp4"
    ):
        return None
    size = addr.get("data_size")
    urls = addr.get("url_list")
    if (
        addr.get("format", "mp4") != "mp4"
        or type(size) is not int
        or not 0 < size <= MAX_COMBINED_BYTES
        or not isinstance(urls, list)
    ):
        return None
    for url in urls:
        if _permitted_url(url):
            return Track(url, size, duration, combined=True)
    return None


def select(raw, duration, *, combined=False):
    """Prefer separate audio. Opt in to authorized MP4 only if audio is unavailable."""
    controls = raw.get("video_control") if isinstance(raw, dict) else None
    if (
        not isinstance(controls, dict)
        or controls.get("allow_download") is not True
        or _restricted(raw)
    ):
        return None, "作品未明确允许保存或受限，跳过音轨"
    if type(duration) not in (float, int) or not 0 < duration <= MAX_SECONDS:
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
    if options:
        return min(options, key=lambda x: x.size), ""
    if combined is not True or not isinstance(video, dict):
        return None, "没有可用的独立音轨"
    download = _mp4(video, "download_addr", duration)
    if download:
        return download, ""
    rates = video.get("bit_rate")
    for entry in [video, *(rates if isinstance(rates, list) else [])]:
        candidate = _mp4(entry, "play_addr", duration)
        if candidate:
            options.append(candidate)
    if not options:
        return None, "没有符合条件的可保存 MP4"
    return min(options, key=lambda x: x.size), ""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _read(track, dest, stop):
    limit = MAX_COMBINED_BYTES if track.combined is True else MAX_BYTES
    if (
        not _permitted_url(track.url)
        or type(track.combined) is not bool
        or type(track.duration) not in (int, float)
        or type(track.size) is not int
        or not 0 < track.size <= limit
        or not 0 < track.duration <= MAX_SECONDS
    ):
        raise Skip
    if stop():
        raise InterruptedError
    # No session cookies, user-provided URLs, redirects, or retries.
    req = Request(track.url, headers={"Referer": "https://www.douyin.com/"})
    deadline = time.monotonic() + 180
    try:
        with build_opener(NoRedirect()).open(req, timeout=15) as response:
            if response.status != 200:
                raise Skip
            declared = response.headers.get("Content-Length")
            if declared is not None and (
                not re.fullmatch(r"[0-9]{1,12}", str(declared))
                or int(declared) != track.size
            ):
                raise Skip
            n = 0
            with dest.open("xb") as out:
                while True:
                    if stop():
                        raise InterruptedError
                    if time.monotonic() > deadline:
                        raise Skip
                    buf = response.read(min(128 * 1024, track.size - n + 1))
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
        path = Path(folder) / ("source.mp4" if track.combined else "speech.m4a")
        _read(track, path, stop)
        if stop():
            raise InterruptedError
        rows = timing.transcribe(
            path,
            progress,
            audio_only=not track.combined,
            combined=track.combined,
            expected_duration=track.duration,
            stop=stop,
        )
        if stop():
            raise InterruptedError
    return [r for r in rows if 0 <= r["start"] < r["end"] <= track.duration + 1]
