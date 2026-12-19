"""Local-first indexing policy. Only numbers, options and timestamps persist."""

from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import catalog
import local_sources

DEFAULTS = dict(
    enabled=False,
    speech=False,
    combined=False,
    budgetMB=1000,
    lastAt="",
    nextAt="",
    paused=False,
)


class Tracks(dict):
    """Ephemeral media handles, never serialized or returned to the browser."""

    def __init__(self, combined=False):
        super().__init__()
        self.combined = combined is True


def roots():
    return [
        Path(name).expanduser()
        for name in os.environ.get("SHIMIAO_LIBRARY", "").split(os.pathsep)
        if name and Path(name).expanduser().is_absolute()
    ]


def options(shelf):
    return {**DEFAULTS, **shelf.get("auto", {})}


def settings(req, features):
    data = {k: req.get(k) for k in ("enabled", "speech", "combined", "budgetMB")}
    for name in ("enabled", "speech", "combined"):
        catalog.check(type(data[name]) is bool, "请检查自动索引选项")
    size = data["budgetMB"]
    catalog.check(
        type(size) is int and 100 <= size <= 10000,
        "每批流量请输入 100 到 10000 之间的整数 MB",
    )
    catalog.check(not data["enabled"] or features["sync"], "请先安装浏览器组件")
    catalog.check(not data["speech"] or features["asr"], "请先配置本机听写模型")
    catalog.check(
        not data["combined"] or (data["speech"] and features["sync"]),
        "处理合流视频需要浏览器和本机模型",
    )
    return {**DEFAULTS, **data}


def finished(options, paused=False, now=None):
    now = now or datetime.now()
    return dict(
        options,
        lastAt=now.isoformat(timespec="seconds"),
        paused=paused,
        nextAt=""
        if paused
        else (now + timedelta(hours=12)).isoformat(timespec="seconds"),
    )


def due(options, now=None):
    if not options["enabled"] or options["paused"]:
        return False
    now = now or datetime.now()
    return not options["nextAt"] or options["nextAt"] <= now.isoformat(
        timespec="seconds"
    )


def coverage(rows, ready):
    result = dict(
        videos=0,
        timed=0,
        chaptersOnly=0,
        plainOnly=0,
        metadataOnly=0,
        screenOnly=0,
        localReady=0,
        gaps=dict(track=0, combined=0, blocked=0, silent=0, other=0),
    )
    for key, d in rows.items():
        if d["kind"] != "video" or not d.get("live") or d.get("demo"):
            continue
        result["videos"] += 1
        if d.get("times"):
            result["timed"] += 1
            continue
        gap = {
            "下次同步时可选本机听写": "track",
            "没有可用的独立音轨": "combined",
            "作品未明确允许保存，跳过音轨": "blocked",
            "作品未明确允许保存或受限，跳过音轨": "blocked",
            "未识别到有效中文语音": "silent",
        }.get(d.get("indexStatus"), "other")
        result["gaps"][gap] += 1
        if (key in ready or d.get("local")) and not (
            d.get("screen") and gap == "silent"
        ):
            result["localReady"] += 1
        if d.get("chapters"):
            result["chaptersOnly"] += 1
        elif d.get("screen"):
            result["screenOnly"] += 1
        elif d.get("transcript"):
            result["plainOnly"] += 1
        else:
            result["metadataOnly"] += 1
    return result


def match(items, movie_for, stop):
    matches = local_sources.collect(items, roots(), stop)
    for k, d in items.items():
        if d["kind"] != "video" or d.get("times"):
            continue
        path = movie_for(k)
        if path.is_file() and not path.is_symlink():
            matches.setdefault(k, local_sources.Local()).path = path
    return matches


def plan(shelf, keys, matches, tracks, speech, budget, *, track_limit=0):
    """Never replace a reviewed cue. Prefer usable local assets over a fresh transfer."""
    queue = {}
    deferred = 0
    imported = 0
    web = []
    local = []
    for key in keys:
        row = shelf["items"][key]
        if row["kind"] != "video":
            continue
        asset = matches.get(key)
        if asset and asset.transcript and not row.get("transcript"):
            row["transcript"] = asset.transcript
        if row.get("times"):
            row["indexStatus"] = ""
            continue
        if asset and asset.times:
            times = catalog.valid_times(asset.times, duration=row["duration"])
            if times:
                row.update(times=times, indexSource="library", indexStatus="")
                imported += 1
                continue
        if not speech:
            continue
        if (
            asset
            and asset.path
            and row.get("screen")
            and row.get("indexStatus") == "未识别到有效中文语音"
        ):
            continue
        if asset and asset.path:
            local.append((row["duration"], key, asset.path))
        elif key in tracks:
            web.append((key, tracks[key]))
    # The URL of a short-lived remote track might expire during a long local job.
    # Process eligible small transfers first. Deduct the full advertised cost even on error.
    for k, track in sorted(web, key=lambda pair: (pair[1].combined, pair[1].size)):
        if track_limit and len(queue) >= track_limit:
            deferred += 1
            shelf["items"][k]["indexStatus"] = (
                "超出本次条数，留待下次同步"
                if track.combined
                else "下次同步时可选本机听写"
            )
            continue
        if track.size > budget:
            deferred += 1
            shelf["items"][k]["indexStatus"] = "超出本次流量预算，留待下次同步"
            continue
        budget -= track.size
        queue[k] = track
    for _, k, path in sorted(local):
        queue[k] = path
    for k in queue:
        shelf["items"][k]["indexStatus"] = "等待听写，未完成时可再次索引"
    return queue, imported, deferred
