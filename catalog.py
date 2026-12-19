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
    stamp = r"(?:(?:[0-9]{1,6}):)?[0-9]{1,2}:[0-9]{2}[,.][0-9]{1,3}"
    pattern = re.compile(rf"^({stamp})[ \t]*-->[ \t]*({stamp})(?:[ \t].*)?$")

    def sec(raw):
        parts = raw.replace(",", ".").split(":")
        if float(parts[-1]) >= 60 or (len(parts) == 3 and int(parts[-2]) >= 60):
            return None
        value = 0
        for group in parts:
            value = 60 * value + float(group)
        return _seconds(value)

    value = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
    rows = []
    for part in re.split(r"\n[ \t]*\n", value):
        lines = part.strip().splitlines()
        if not lines or re.match(r"^(NOTE|STYLE|REGION)(?:\s|$)", lines[0]):
            continue
        # VTT may include a cue identifier, SRT a sequence number.
        for i, line in enumerate(lines[:2]):
            match = pattern.fullmatch(line.strip())
            if match:
                a, b = map(sec, match.group(1, 2))
                body = text(re.sub("<[^>]+>", "", "\n".join(lines[i + 1 :])), 1500)
                if a is not None and b is not None and b > a and body:
                    rows.append(dict(start=a, end=b, text=body))
                break
            if "-->" in line:
                break
    check(rows, "未读到字幕，请使用 UTF-8 编码的 SRT 或 VTT 文件")
    return sorted(rows, key=lambda x: x["start"])


def _index_text(value, size=1500):
    if not isinstance(value, str):
        return ""
    # 网页字幕和章节只取可读文字，丢弃播放地址、查询参数等。
    return text(re.sub(r"(?i)(?:[a-z]{1,12}:)?//\S+", "", value), size)


def _seconds(value, divisor=1):
    """无效时间与合法的 0 秒分开处理，避免将缺失时间的文字定位到片头。"""
    if type(value) not in (str, int, float):
        return None
    try:
        n = float(value) / divisor
    except (ValueError, OverflowError):
        return None
    return n if 0 <= n <= 1e8 else None


def valid_times(rows, *, native=False, duration=0):
    if not isinstance(rows, list):
        return []
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if native and "start_ms" in row:
            a = _seconds(row["start_ms"], 1000)
            b = _seconds(row.get("end_ms"), 1000)
        else:
            a = _seconds(row.get("start"))
            b = _seconds(row.get("end"))
        if a is None or b is None:
            continue
        if duration:
            b = min(b, duration)
        body = _index_text(row.get("text"))
        if b > a and body:
            result.append(dict(start=a, end=b, text=body))
    return sorted(result, key=lambda entry: entry["start"])


def _chapters(raw, duration):
    info = raw.get("recommend_chapter_info")
    recommended = info.get("recommend_chapter_list") if isinstance(info, dict) else None
    entries = {}
    for rows in (raw.get("chapter_list"), recommended):
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            start = _seconds(row.get("timestamp"), 1000)
            if start is None or (duration and start >= duration):
                continue
            fields = [_index_text(row.get(k)) for k in ("desc", "detail")]
            label = " · ".join(dict.fromkeys(filter(None, fields)))[:1500]
            if label:
                entries.setdefault(start, label)

    starts = sorted(entries)
    result = []
    for i, start in enumerate(starts):
        # 末章缺少视频时长时，只给出一个短预览范围。
        end = starts[i + 1] if i + 1 < len(starts) else duration or start + 15
        result.append(dict(start=start, end=end, text=entries[start]))
    return result


def _captions(video, duration):
    """选择第一条含有效逐句时间的内嵌字幕轨，不读取外链，也不混合多语轨。"""
    if not isinstance(video, dict):
        return []
    tracks = video.get("subtitle_infos")
    if not isinstance(tracks, list):
        tracks = []
    for track in [
        *tracks,
        {"vtt": video.get("subtitle_vtt"), "srt": video.get("subtitle_srt")},
    ]:
        if not isinstance(track, dict):
            continue
        cues = valid_times(track.get("cues"), native=True, duration=duration)
        if cues:
            return cues
        for key in ("vtt", "inline_vtt", "content", "srt", "inline_srt"):
            content = track.get(key)
            if not isinstance(content, str) or len(content) > 8_000_000:
                continue
            content = content.lstrip("\ufeff \r\n\t")
            if "-->" not in content:
                continue
            if key not in ("srt", "inline_srt") and not content.startswith("WEBVTT"):
                continue
            try:
                cues = valid_times(parse_sub(content.encode("utf8")), duration=duration)
            except ValueError:
                continue
            if cues:
                return cues
    return []


def web_text(raw: dict, duration: float) -> dict:
    """只解析视频响应自带的章节和时间字幕。普通发布文案不参与。"""
    duration = number(duration)
    result = {}
    chapters = _chapters(raw, duration)
    if chapters:
        result["chapters"] = chapters
    times = _captions(raw.get("video"), duration) or _captions(raw, duration)
    if times:
        result.update(times=times, indexSource="captions")
    return result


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
    times = valid_times(raw.get("times"))
    source = raw.get("indexSource")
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
        times=times,
        chapters=valid_times(raw.get("chapters")),
        screen=valid_times(raw.get("screen"), duration=number(raw.get("duration"))),
        indexSource=source
        if times and source in ("audio", "captions", "combined", "local", "library")
        else "",
        indexStatus=_index_text(raw.get("indexStatus"), 120),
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
            if not item["times"]:
                item["indexSource"] = previous["indexSource"]
            for k in item:
                if k != "indexSource" and not item[k]:
                    item[k] = previous[k]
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
        for field in (
            "title",
            "author",
            "category",
            "transcript",
            "duration",
            "chapters",
            "screen",
        ):
            if old.get(field) and (
                not incoming.get(field) or field == "transcript" or not online
            ):
                combined[field] = old[field]
        # 时间字幕与来源必须成对保留。旧版手动关联字幕没有来源字段。
        if old.get("times"):
            combined["times"] = old["times"]
            combined["indexSource"] = old.get("indexSource", "")
            combined["indexStatus"] = old.get("indexStatus", "")
        elif not incoming.get("times") and old.get("indexStatus"):
            combined["indexStatus"] = old["indexStatus"]
        combined["imported"] = bool(old.get("imported") or not online)
        entries[key] = combined
        if any(meta.values()) and key not in state["by"]:
            state["by"][key] = meta
            folder = meta.get("folder")
            if folder and folder not in state["folders"]:
                state["folders"].append(folder)


def export(shelf):
    """导出可移植的字段，跳过旧数据中可能残留的媒体信息。"""
    state = shelf["state"]
    return dict(
        format="shimiao-1",
        folders=state["folders"],
        items=[
            {
                **normalize(item),
                "imported": bool(item.get("imported")),
                "meta": state["by"].get(key, {}),
            }
            for key, item in shelf["items"].items()
        ],
    )
