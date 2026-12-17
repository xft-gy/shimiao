"""Portable, offline collection format.

Identifiers are strings. Rebuild work URLs from validated path components.
Imported data is never interpreted as a file path, program or remote media.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
import uuid
from pathlib import Path
from urllib.parse import urlsplit

KINDS = {"video": "video", "image": "note", "article": "article"}
DIGITS = re.compile(r"[0-9]{8,22}")
DEMO_ID = "0"


def check(ok, msg="输入无效"):
    if not ok:
        raise ValueError(msg)


def text(value, size=80):
    if not isinstance(value, (str, int, float)):
        return ""
    return (
        str(value).encode("utf8", "replace").decode().replace("\x00", "").strip()[:size]
    )


def number(value):
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return n if math.isfinite(n) and 0 <= n <= 1e8 else 0


def duration(path: Path):
    """Read the movie header without a third-party decoder."""
    with path.open("rb") as f:
        for _ in range(96):
            hdr = f.read(8)
            if len(hdr) != 8:
                break
            size = int.from_bytes(hdr[:4], "big")
            start = 8
            if size == 1:
                size = int.from_bytes(f.read(8), "big")
                start = 16
            if not start <= size <= 2**48:
                break
            if hdr[4:] == b"moov":
                continue
            if hdr[4:] == b"mvhd":
                wide = f.read(1) == b"\1"
                f.seek(19 if wide else 11, 1)
                rate = int.from_bytes(f.read(4), "big")
                ticks = int.from_bytes(f.read(8 if wide else 4), "big")
                return number(ticks / rate) if rate else 0
            f.seek(size - start, 1)
    return 0


def parse_sub(data):
    stamp = r"(?:(?:\d+):)?\d{1,2}:\d{2}[,.]\d{1,3}"
    pattern = re.compile("(" + stamp + r")\s*-->\s*(" + stamp + r")[^\n]*\n(.+)", re.S)

    def sec(raw):
        value = 0
        for group in raw.replace(",", ".").split(":"):
            value = 60 * value + float(group)
        return number(value)

    rows = []
    for part in re.split(r"\n[ \t]*\n", data.decode("utf-8-sig").replace("\r", "")):
        match = pattern.search(part)
        if match:
            a, b = map(sec, match.group(1, 2))
            body = text(re.sub("<[^>]+>", "", match[3]), 1500)
            if b > a and body:
                rows.append(dict(start=a, end=b, text=body))
    check(rows, "未读到字幕，请使用 UTF-8 编码的 SRT 或 VTT 文件")
    return sorted(rows, key=lambda x: x["start"])


def valid_times(rows):
    if not isinstance(rows, list):
        return []
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        a, b = number(row.get("start")), number(row.get("end"))
        body = text(row.get("text"), 1500)
        if b > a and body:
            result.append(dict(start=a, end=b, text=body))
    return sorted(result, key=lambda entry: entry["start"])


def label_data(meta):
    if not isinstance(meta, dict):
        return {}
    tags = meta.get("tags", [])
    if isinstance(tags, str):
        tags = re.split("[,，、]", tags)
    tags = (
        list(dict.fromkeys(text(s, 28) for s in tags if text(s, 28)))[:20]
        if isinstance(tags, list)
        else []
    )
    marks = []
    if isinstance(meta.get("marks"), list):
        for item in meta["marks"]:
            if not isinstance(item, dict):
                continue
            a, b = number(item.get("start")), number(item.get("end"))
            name = text(item.get("name"), 120)
            if b > a and name:
                marks.append(dict(id=uuid.uuid4().hex[:12], name=name, start=a, end=b))
    return dict(
        folder=text(meta.get("folder"), 45),
        tags=tags,
        marks=marks,
        note=text(meta.get("note"), 2000),
        **{k: meta.get(k) is True for k in ("pin", "seen", "archive")},
    )


def normalize(raw):
    check(isinstance(raw, dict), "每条收藏应是一条对象记录")
    key = text(raw.get("id") or raw.get("作品ID"), 40).lstrip("'")
    check(not isinstance(raw.get("id"), float), "请用字符串保存作品 ID")
    link = text(raw.get("url") or raw.get("链接") or raw.get("原作品"), 4096)
    kind = text(raw.get("kind"))
    if link:
        parsed = urlsplit(link)
        match = re.fullmatch(r"/(video|note|article)/([0-9]{8,22})/?", parsed.path)
        check(
            parsed.scheme in ("http", "https")
            and parsed.netloc.lower() in ("www.douyin.com", "douyin.com")
            and match,
            "请用抖音作品的完整网页链接。短链接请先在浏览器中展开",
        )
        check(not key or key == match[2], "ID 与作品链接不匹配")
        kind = "image" if match[1] == "note" else match[1]
        key = match[2]
    check(DIGITS.fullmatch(key), "需要有效的作品 ID 或完整抖音作品链接")
    check(not kind or kind in KINDS, "kind 请填 video、image 或 article")
    return dict(
        id=key,
        kind=kind,
        title=text(
            raw.get("title") or raw.get("标题") or raw.get("完整发布文案"), 3000
        ),
        author=text(raw.get("author") or raw.get("作者"), 160),
        transcript=text(raw.get("transcript") or raw.get("正文"), 2_000_000),
        category=text(raw.get("category") or raw.get("主分类"), 120),
        duration=number(raw.get("duration")),
        times=valid_times(raw.get("times")),
    )


def unpack(value):
    """Read a UTF-8 list or backup before making any changes to the shelf."""
    check(isinstance(value, str), "需要清单文本")
    value = value.lstrip("\ufeff").strip()
    check(value, "清单为空")
    folders = []
    backup = False
    if value[0] in "[{":
        content = json.loads(value)
        if isinstance(content, dict) and "items" in content:
            backup = content.get("format") == "shimiao-1"
            if isinstance(content.get("folders"), list):
                folders = [text(f, 45) for f in content["folders"] if text(f, 45)]
            content = content["items"]
        if isinstance(content, dict):
            content = [content]
    elif value.startswith(("https://", "http://")):
        content = [{"url": line.strip()} for line in value.splitlines() if line.strip()]
    else:
        csv.field_size_limit(2_000_000)
        content = list(csv.DictReader(io.StringIO(value), skipinitialspace=True))
    check(
        isinstance(content, list) and (backup or 0 < len(content) <= 30000),
        "请提供 1 至 30000 条记录",
    )
    items = {}
    for i, raw in enumerate(content, 1):
        if isinstance(raw, str):
            raw = {"url": raw}
        try:
            item = normalize(raw)
        except ValueError as ex:
            raise ValueError(f"第 {i} 条无效。{ex}") from ex
        meta = label_data(raw.get("meta", raw))
        if item["id"] in items:
            previous, labels = items[item["id"]]
            item = {k: v or previous.get(k, v) for k, v in item.items()}
            if not any(meta.values()):
                meta = labels
        items[item["id"]] = (item, meta)
    return items, folders


def merge(shelf, content, folders=(), online=False):
    """Merge by ID. Local annotations and subtitle timing take precedence."""
    entries = shelf["items"]
    state = shelf["state"]
    for folder in folders:
        if folder and folder not in state["folders"]:
            state["folders"].append(folder)
    for key, (incoming, meta) in content.items():
        old = entries.get(key, {})
        combined = {**old, **incoming}
        # An ID alone doesn't tell us the type. Prefer a supplied work URL.
        combined["kind"] = incoming.get("kind") or old.get("kind") or "video"
        for field in ("title", "author", "category", "transcript", "duration", "times"):
            if old.get(field) and (
                not incoming.get(field)
                or field in ("times", "transcript")
                or not online
            ):
                combined[field] = old[field]
        combined["imported"] = bool(old.get("imported") or not online)
        entries[key] = combined
        if any(meta.values()) and key not in state["by"]:
            state["by"][key] = meta
            folder = meta.get("folder")
            if folder and folder not in state["folders"]:
                state["folders"].append(folder)


def export(shelf):
    state = shelf["state"]
    return dict(
        format="shimiao-1",
        folders=state["folders"],
        items=[
            {**item, "meta": state["by"].get(key, {})}
            for key, item in shelf["items"].items()
        ],
    )
