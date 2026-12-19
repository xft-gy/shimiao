"""Index visible headings in short, silent local videos. No screen capture or network."""

from __future__ import annotations

import json
import os
import re
from fractions import Fraction
import subprocess
import sys
import time
from pathlib import Path
import threading

import catalog

MAX_SECONDS = 60
MAX_SAMPLES = 60


def enabled():
    return (
        sys.platform == "darwin"
        and os.environ.get("SHIMIAO_SCREEN_TEXT", "1") == "1"
        and Path("/usr/bin/swift").is_file()
        and (
            Path("/Library/Developer/CommandLineTools/usr/bin/swift").is_file()
            or Path(
                "/Applications/Xcode.app/Contents/Developer/usr/bin/swift"
            ).is_file()
        )
    )


def headings(lines):
    # Skip small body text, unstable punctuation and possible one-character artifacts.
    result = []
    for row in lines:
        if row["h"] < 0.020:
            continue
        s = " ".join(row["text"].split()).strip(" ，。.,、*｜|:：")
        if len(re.findall(r"\w", s)) < 2 or s.isdigit():
            continue
        if s not in result:
            result.append(s)
    return result[:12]


def group(samples, duration):
    """A time is a sampled location. Never extrapolate to the previous card."""
    groups = []
    for start, end, lines in samples:
        names = headings(lines)
        if not names or not 0 <= start < end <= duration:
            continue
        if groups:
            previous = groups[-1]
            shared = set(previous["names"]) & set(names)
            longest = max(len(previous["names"]), len(names))
            if start - previous["end"] <= 1.1 and len(shared) / longest >= 0.7:
                previous["end"] = end
                if len(names) > len(previous["names"]):
                    previous["names"] = names
                continue
        groups.append(dict(start=start, end=end, names=names))
    return catalog.valid_times(
        [
            dict(start=g["start"], end=g["end"], text=" · ".join(g["names"])[:240])
            for g in groups
        ],
        duration=duration,
    )


def scan(path, duration, stop=lambda: False):
    if not enabled() or path.is_symlink() or not 0 <= duration <= MAX_SECONDS:
        return []
    import av

    times = []
    batch = bytearray()
    step = max(0.32, duration / MAX_SAMPLES)
    with (
        path.open("rb") as f,
        av.open(f, options={"protocol_whitelist": "none"}) as media,
    ):
        if not media.streams.video or not media.duration:
            return []
        measured = media.duration / 1e6
        if not 0 < measured <= MAX_SECONDS or (
            duration and abs(measured - duration) > 1
        ):
            return []
        duration = duration or round(measured, 3)
        if not duration:
            return []
        stream = media.streams.video[0]
        if stream.width * stream.height > 4096 * 2304:
            return []
        origin = float((stream.start_time or 0) * stream.time_base)
        codec = av.CodecContext.create("mjpeg", "w")
        ratio = min(1, 1280 / max(stream.width, stream.height))
        codec.width = max(2, int(stream.width * ratio) // 2 * 2)
        codec.height = max(2, int(stream.height * ratio) // 2 * 2)
        codec.pix_fmt = "yuvj420p"
        codec.time_base = Fraction(1, 1000)
        for n, frame in enumerate(media.decode(stream)):
            if stop():
                raise InterruptedError
            if n > 7200 or len(times) >= MAX_SAMPLES:
                break
            if frame.time is None:
                continue
            start = round(frame.time - origin, 3)
            if start >= duration:
                break
            if start < step * len(times):
                continue
            thumb = frame.reformat(
                width=codec.width, height=codec.height, format=codec.pix_fmt
            )
            thumb.pts = len(times)
            thumb.time_base = codec.time_base
            thumb.pict_type = 0
            payload = b"".join(bytes(packet) for packet in codec.encode(thumb))
            if not payload or len(batch) + 4 + len(payload) > 16 * 1024**2:
                return []
            batch.extend(len(payload).to_bytes(4, "big"))
            batch.extend(payload)
            times.append(start)
    if not times:
        return []
    script = Path(__file__).with_suffix(".swift")
    with subprocess.Popen(
        ["/usr/bin/swift", str(script)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    ) as child:
        finished = threading.Event()
        deadline = time.monotonic() + 150

        def monitor():
            while not finished.wait(0.25):
                if stop() or time.monotonic() > deadline:
                    child.kill()
                    return

        watcher = threading.Thread(target=monitor, daemon=True)
        watcher.start()
        try:
            output, _ = child.communicate(input=batch)
        finally:
            finished.set()
            watcher.join()
            if child.poll() is None:
                child.kill()
                child.wait()
        if stop():
            raise InterruptedError
        rows = output.splitlines()
        if child.returncode or len(rows) != len(times):
            return []
        return group(
            zip(times, times[1:] + [duration], map(json.loads, rows)), duration
        )
