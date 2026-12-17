"""只在用户指定的本地目录中按作品 ID 匹配资料，不移动、复制或修改文件。"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path

import catalog

_MAX_DEPTH = 4
_MAX_ENTRIES = 40_000
_MAX_MEDIA = 3 * 1024**3
_MAX_TEXT = 8_000_000
_MAX_TOTAL_TEXT = 64 * 1024**2
_FOLDER = re.compile(r"([0-9]{8,22})(?:_.+)?")
_AUDIO = {".m4a", ".aac", ".mp3", ".wav", ".flac", ".ogg", ".opus"}
_VIDEO = {".mp4", ".mov", ".m4v", ".webm", ".mkv"}
_SUB = {".srt", ".vtt"}
_MEDIA_NAMES = {"video", "audio", "speech"}
_SUB_NAMES = _MEDIA_NAMES | {
    "captions",
    "caption",
    "subtitles",
    "subtitle",
    "transcript",
}


@dataclass(repr=False)
class Local:
    """仅用于本轮处理。只把 times、transcript 和转写结果写入清单。"""

    path: Path | None = None
    times: list[dict] = field(default_factory=list)
    transcript: str = ""


def _link(path):
    # Windows 目录联接点也是重解析点，单用 is_symlink 无法排除。
    info = path.lstat()
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _read_text(path, size_limit):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= size_limit:
        return ""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as file:
        data = file.read(size_limit + 1)
    return data.decode("utf-8-sig") if len(data) <= size_limit else ""


def _matches(folder, key):
    path = folder / "meta.json"
    try:
        if _link(path):
            return False
    except FileNotFoundError:
        return True
    meta = json.loads(_read_text(path, 256 * 1024))
    if not isinstance(meta, dict):
        return False
    ids = [meta[k] for k in ("aweme_id", "id") if k in meta]
    return bool(ids) and all(type(x) in (int, str) and str(x) == key for x in ids)


def collect(items: dict, roots: list[Path], stop=lambda: False) -> dict[str, Local]:
    """优先级由 roots 顺序及文件名决定。同一作品可同时匹配字幕、文稿和媒体。"""
    matches = {}
    left = _MAX_ENTRIES
    budget = _MAX_TOTAL_TEXT

    def cancel():
        if stop():
            raise InterruptedError

    def visit(folder, depth):
        nonlocal left, budget
        cancel()
        group = _FOLDER.fullmatch(folder.name)
        owner = group[1] if group else None
        if owner and (owner not in items or not _matches(folder, owner)):
            return

        # 逐项计数后再排序，避免在超大目录上无界枚举。
        paths = []
        with os.scandir(folder) as entries:
            for entry in entries:
                cancel()
                if left <= 0:
                    break
                left -= 1
                if not entry.name.startswith("."):
                    paths.append(Path(entry.path))
        for path in sorted(paths):
            cancel()
            try:
                if _link(path):
                    continue
                info = path.lstat()
                if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_HIDDEN:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    if depth < _MAX_DEPTH and left > 0 and not owner:
                        visit(path, depth + 1)
                    continue
                if not stat.S_ISREG(info.st_mode) or info.st_size <= 0:
                    continue
                suffix = path.suffix.lower()
                stem = path.stem.lower()
                if catalog.DIGITS.fullmatch(stem):
                    if owner and stem != owner:
                        continue
                    key = stem
                elif owner and (
                    (suffix == ".txt" and stem == "transcript")
                    or (suffix in _SUB and stem in _SUB_NAMES)
                    or ((suffix in _AUDIO or suffix in _VIDEO) and stem in _MEDIA_NAMES)
                ):
                    key = owner
                else:
                    continue
                if key not in items or items[key].get("kind", "video") != "video":
                    continue
                local = matches.get(key) or Local()
                if suffix in _VIDEO or suffix in _AUDIO:
                    if info.st_size > _MAX_MEDIA or local.path:
                        continue
                    local.path = path
                elif suffix in _SUB or suffix == ".txt":
                    if (suffix in _SUB and local.times) or (
                        suffix == ".txt" and local.transcript
                    ):
                        continue
                    if info.st_size > min(_MAX_TEXT, budget):
                        continue
                    budget -= info.st_size
                    body = _read_text(path, info.st_size)
                    if suffix in _SUB:
                        local.times = catalog.parse_sub(body.encode("utf-8"))
                    else:
                        if (
                            body.startswith("--- 文案 ---")
                            and "--- 转写 ---" not in body
                        ):
                            continue
                        body = body.split("--- 转写 ---", 1)[-1]
                        local.transcript = catalog.text(body, 2_000_000)
                        if not local.transcript:
                            continue
                else:
                    continue
                matches[key] = local
            except InterruptedError:
                raise
            except (OSError, ValueError, RecursionError):
                continue

    for root in roots:
        cancel()
        if left <= 0:
            break
        try:
            folder = Path(root).absolute()
            if ".." in folder.parts or any(
                _link(p) for p in [*reversed(folder.parents), folder]
            ):
                continue
            visit(folder, 0)
        except InterruptedError:
            raise
        except (OSError, ValueError, RecursionError):
            continue
    cancel()
    return matches
