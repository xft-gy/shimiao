"""Local-first indexing and snapshot policy. Media handles never persist."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta
from pathlib import Path

import catalog
import local_sources

DEFAULTS = dict(
    enabled=False,
    speech=False,
    combined=False,
    recover=False,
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
    data["recover"] = req.get("recover", False)
    for name in ("enabled", "speech", "combined", "recover"):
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
    catalog.check(
        not data["recover"] or (data["speech"] and features["sync"]),
        "补查独立音轨需要同步组件和本机听写",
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


def record_sync(shelf, incoming, at):
    """Merge a finished listing without interpreting an absent ID as a deletion.

    "synced" is the working set, not necessarily the set the site just returned.
    Store the previous ID snapshot and the missing IDs, never duplicate item bodies.
    Keep the baseline fixed while incomplete pages are being reconciled.
    """
    received = dict.fromkeys(incoming)
    catalog.check(received, "清单为空，已保留此前的同步记录")
    previous = shelf["synced"]
    old = shelf.get("syncSnapshot")
    missing = [k for k in previous if k not in received]
    accepted = False
    # Preserve undo across restarts and subsequent polls of an accepted list.
    # A *new* discrepancy is compared against the newly accepted scope.
    if old and old["accepted"] and not missing:
        missing = [k for k in old["missing"] if k not in received]
        accepted = bool(missing)

    active = list(received) if accepted else [*received, *missing]
    if old and at == shelf["at"] and active == previous and missing == old["missing"]:
        return
    baseline, baseline_at = previous, shelf["at"]
    if old and old["missing"] and (not old["accepted"] or accepted):
        baseline, baseline_at = old["baseline"], old["baselineAt"]
    shelf.update(
        synced=active,
        at=at,
        syncSnapshot=dict(
            baseline=baseline,
            baselineAt=baseline_at,
            missing=missing,
            accepted=accepted,
            token=secrets.token_hex(16),
        ),
    )


def sync_review(shelf):
    """Only expose counts and a revision token, not another copy of the list."""
    if not shelf["synced"]:
        return None
    snap = shelf.get("syncSnapshot", {})
    baseline = set(snap.get("baseline", shelf["synced"]))
    missing = snap.get("missing", [])
    retained = len(shelf["synced"])
    accepted = snap.get("accepted", False)
    return dict(
        received=retained if accepted else retained - len(missing),
        retained=retained,
        previous=len(baseline),
        added=len((set(shelf["synced"]) | set(missing)) - baseline),
        missing=len(missing),
        pending=bool(missing) and not accepted,
        token=snap.get("token", ""),
        at=shelf["at"],
        baselineAt=snap.get("baselineAt", shelf["at"]),
        canRestore=accepted,
    )


def review_change(shelf, token, *, accept):
    """Return a new view membership only. Items and annotations remain intact."""
    snap = shelf.get("syncSnapshot")
    catalog.check(
        snap
        and snap["missing"]
        and snap["token"] == token
        and snap["accepted"] != accept,
        "清单已变化，请刷新后再确认。",
    )
    if accept:
        excluded = set(snap["missing"])
        active = [k for k in shelf["synced"] if k not in excluded]
    else:
        active = [*shelf["synced"], *snap["missing"]]
    return dict(
        shelf,
        synced=active,
        syncSnapshot=dict(snap, accepted=accept, token=secrets.token_hex(16)),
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
        elif key in tracks and not shelf.get("state", {}).get("by", {}).get(
            key, {}
        ).get("archive"):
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


def recovery_candidates(shelf, incoming):
    """Only formerly listed *separate audio* candidates. Never imported links."""
    pending = set(shelf.get("audioBacklog", ()))
    meta = shelf.get("state", {}).get("by", {})
    candidates = {}
    for key in shelf.get("synced", ()):
        if key in incoming or meta.get(key, {}).get("archive"):
            continue
        row = shelf["items"][key]
        if row.get("kind") != "video" or row.get("times"):
            continue
        if row.get("indexStatus") == "下次同步时可选本机听写":
            candidates[key] = row
        elif key in pending and row.get("indexStatus") in (
            "等待听写，未完成时可再次索引",
            "超出本次流量预算，留待下次同步",
            "音轨或转写暂不可用，可在下次同步时重试",
        ):
            candidates[key] = row
    return candidates


def remember_audio(shelf, incoming, tracks):
    """Store IDs only, and discard a stale hint on any contradictory response."""
    prior = set(shelf.get("audioBacklog", ()))
    prior.update(
        key
        for key in shelf["synced"]
        if shelf["items"][key].get("indexStatus") == "下次同步时可选本机听写"
    )
    prior.difference_update(incoming)
    for key, row in incoming.items():
        track = tracks.get(key)
        if (track is not None and not track.combined) or (
            row.get("indexStatus") == "下次同步时可选本机听写"
        ):
            prior.add(key)
    shelf["audioBacklog"] = [
        key
        for key in shelf["synced"]
        if key in prior
        and not shelf["items"][key].get("times")
        and shelf["items"][key].get("indexStatus") != "未识别到有效中文语音"
    ]
