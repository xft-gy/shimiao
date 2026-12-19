"""Shimiao • single-user, loopback-only video library."""

from __future__ import annotations

import copy
import hashlib
import http.client
import importlib.util
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
import webbrowser
from collections import Counter
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import agent_search
import audio_index
import browser_session
import catalog
import douyin
import timing
import indexing
import semantic
import screen_text
from catalog import DEMO_ID, check, parse_sub, text

HERE = Path(__file__).resolve().parent
DATA = (
    Path(os.environ.get("SHIMIAO_DATA", Path.home() / ".shimiao"))
    .expanduser()
    .resolve()
)
PORT = int(os.environ.get("SHIMIAO_PORT", "18357"))
HOST = "127.0.0.1:" + str(PORT)
URL = "http://" + HOST
DB = DATA / "shelf.json"
FF = shutil.which("ffmpeg")
player_status = dict(busy=False, label="", error=False, rev=0, actual=None)
job_thread = None
local_ready = set()
scheduler_exit = threading.Event()
job = {
    "reading": False,
    "busy": False,
    "label": "",
    "value": 0,
    "error": False,
    "rev": 0,
}
lock = threading.RLock()
stop = threading.Event()
thumbslots = threading.Semaphore(2)
shelf = {}
allrows = {}
view = {}
search_engine = semantic.Engine()


def library_id():
    # A local client can detect a wrong library without disclosing a home path.
    return hashlib.sha256(os.path.normcase(str(DATA)).encode()).hexdigest()


def release_skill():
    """Ask only a matching, idle background server to yield to manual startup."""
    conn = http.client.HTTPConnection("127.0.0.1", PORT, timeout=1)
    try:
        conn.request("GET", "/health")
        health = json.loads(conn.getresponse().read(1024))
        if not isinstance(health, dict) or not (
            health.get("app") == "shimiao-community-v1"
            and health.get("background") is True
            and health.get("library") == library_id()
        ):
            return False
        conn.request("POST", "/api/skill-release", b"{}", {"X-Shimiao": "1"})
        return conn.getresponse().status == 200
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


@contextmanager
def data_lock(directory: Path, *, handoff=False):
    """服务和备份恢复共用同一把进程锁。文件一直保留，避免删掉锁时产生竞态。"""
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = directory / ".shimiao.lock"
        if path.is_symlink():
            raise SystemExit("数据目录中的锁文件不能是符号链接。")
        handle = path.open("a+b")
    except OSError:
        raise SystemExit("无法打开数据目录的锁文件，请检查目录权限。") from None

    with handle:
        try:
            if os.name == "nt":
                import msvcrt

                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)

                def acquire():
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                def acquire():
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            try:
                acquire()
            except OSError:
                if not handoff or not release_skill():
                    raise
                for _ in range(60):
                    time.sleep(0.1)
                    try:
                        acquire()
                        break
                    except OSError:
                        continue
                else:
                    raise
        except OSError:
            raise SystemExit(
                "无法锁定数据目录。请关闭使用此目录的拾秒服务或恢复任务，"
                "并确认文件系统支持文件锁。"
            ) from None
        # 正常关闭和进程异常退出时，操作系统都会释放文件锁。
        yield


def init(*, background=False):
    global shelf
    os.umask(0o077)
    for key in ("", "paired", "thumbs"):
        (DATA / key).mkdir(mode=0o700, exist_ok=True, parents=True)
        check(not (DATA / key).is_symlink(), "数据目录不能是符号链接")
    if DB.is_file():
        shelf = json.loads(DB.read_text("utf8"))
        check(shelf.get("version") == 1, "无法识别本地数据库版本")
    else:
        shelf = dict(
            version=1,
            items={},
            state=dict(folders=[], by={}),
            synced=[],
            at="",
            demo=False,
        )
    # Do not scan external media roots for a query. Explicit indexing still can.
    matches = (
        {} if background else indexing.match(shelf["items"], movie_for, lambda: False)
    )
    _ready(matches)
    refresh()


def _ready(matches, scanned=None):
    if scanned is None:
        local_ready.clear()
    else:
        # A partial site listing didn't recheck files for the other records.
        local_ready.difference_update(scanned)
    local_ready.update(k for k, a in matches.items() if a.times or a.path)


def commit(updated):
    """Publish a complete snapshot only after the new file is durable."""
    global shelf
    temp = DATA / (".shelf-" + secrets.token_hex(8))
    try:
        with temp.open("x", encoding="utf8") as out:
            json.dump(updated, out, ensure_ascii=False, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        temp.replace(DB)
    finally:
        temp.unlink(missing_ok=True)
    shelf = updated
    refresh()


def movie_for(key):
    if key == DEMO_ID:
        return HERE / "demo" / "clip.mp4"
    check(catalog.DIGITS.fullmatch(key))
    return DATA / "paired" / (key + ".mp4")


def missing_components():
    flags = os.environ.get("SHIMIAO_SETUP_MISSING", "").split(",")
    return [name for name in ("sync", "search", "asr") if name in flags]


def refresh():
    missing_setup = missing_components()
    online = set(shelf["synced"])
    missing = set(shelf.get("syncSnapshot", {}).get("missing", ()))
    chosen = {}
    if shelf["demo"]:
        chosen[DEMO_ID] = dict(
            id=DEMO_ID,
            kind="video",
            title="给片子做最后一次检查",
            author="拾秒 · 原创演示",
            category="示例",
            transcript="",
            imported=False,
            times=parse_sub((HERE / "demo" / "captions.srt").read_bytes()),
        )
    for key in [*shelf["synced"], *shelf["items"]]:
        if key not in chosen:
            chosen[key] = dict(shelf["items"][key])
    for key, row in chosen.items():
        demo = key == DEMO_ID
        row.setdefault("chapters", [])
        row.setdefault("screen", [])
        row.setdefault("indexSource", "")
        row.setdefault("indexStatus", "")
        if row["times"]:
            row["indexStatus"] = ""
        row.update(
            demo=demo,
            live=key in online,
            syncMissing=key in missing,
            local=False,
            full=bool(row["times"]),
            hasText=bool(
                row["times"] or row["transcript"] or row["chapters"] or row["screen"]
            ),
            sources=[],
            url=""
            if demo
            else "https://www.douyin.com/" + catalog.KINDS[row["kind"]] + "/" + key,
        )
        row["title"] = row["title"] or "抖音作品 " + key
        movie = movie_for(key)
        if movie.is_file() and not movie.is_symlink():
            row["local"] = True
            row["duration"] = catalog.duration(movie)
    allrows.clear()
    allrows.update(chosen)
    view.update(
        items=list(chosen.values()),
        at=shelf["at"],
        count=len(online),
        status="end" if shelf["at"] else "",
        syncReview=indexing.sync_review(shelf),
        coverage=indexing.coverage(chosen, local_ready),
        auto=indexing.options(shelf),
        features=dict(
            setupMissing=missing_setup,
            onboard=os.environ.get("SHIMIAO_ONBOARD") == "1" and "auto" not in shelf,
            localSources=bool(indexing.roots()),
            sync="sync" not in missing_setup
            and importlib.util.find_spec("playwright") is not None,
            asr="asr" not in missing_setup and timing.available(),
            thumb=bool(FF),
        ),
    )


def report(**fields):
    with lock:
        job.update(**fields)


def open_original(key, a, b):
    """Only accept existing times or a verified group of subtitle cues. The client cannot supply a destination."""
    row = allrows[key]
    check(
        not job.get("recovering"), "正在复核原作品的音轨，完成或停止后可以回抖音播放。"
    )
    check(not job.get("reading"), "请等收藏清单读取完成。")
    check(not player_status["busy"], "正在打开原视频。")
    check(row["kind"] == "video" and not row["demo"], "请选择抖音视频。")
    check(
        type(a) in (int, float)
        and type(b) in (int, float)
        and 0 <= a < b <= 100_000_000,
        "时间无效",
    )
    marks = shelf["state"]["by"].get(key, {}).get("marks", [])
    check(
        any(
            cue["start"] == a and cue["end"] == b
            for group in (row["times"], row["chapters"], row.get("screen", []), marks)
            for cue in group
        )
        or any(
            start == a and end == b for start, end, _ in semantic.windows(row["times"])
        ),
        "请点击已有的章节、字幕或书签。",
    )
    player_status.update(
        busy=True, label="正在打开原视频并核对播放位置…", error=False, actual=None
    )

    def run():
        try:
            result = browser_session.seek(DATA, key, a, b)
        except Exception:
            result = dict(ok=False, message="无法打开原视频，请检查登录状态。")
        with lock:
            marker = f"{int(a // 60):02d}:{int(a % 60):02d}"
            note = result["message"]
            if not result["ok"]:
                note += f" 可打开原作品，手动定位到 {marker}。"
            player_status.update(
                busy=False,
                label=note,
                error=not result["ok"],
                actual=result.get("actual"),
                rev=player_status["rev"] + 1,
            )

    threading.Thread(target=run, daemon=True, name="seek").start()
    return {"ok": True}


def _save_audio(key, times, note, source="audio", *, screen=None):
    with lock:
        if stop.is_set():
            raise InterruptedError
        if shelf["items"][key].get("times"):
            return
        # Copy only the modified row, leaving any intervening user edits intact.
        updated = {**shelf, "items": shelf["items"].copy()}
        row = dict(updated["items"][key], indexStatus=note)
        if times:
            row.update(times=times, indexSource=source)
        if screen and not row.get("screen"):
            row["screen"] = screen
        updated["items"][key] = row
        if key in shelf.get("audioBacklog", ()) and (times or "暂不可用" not in note):
            updated["audioBacklog"] = [i for i in shelf["audioBacklog"] if i != key]
        commit(updated)
        job["rev"] += 1


def _listen(queue):
    saved = failures = visual = 0
    total = len(queue)
    for i, (key, track) in enumerate(queue.items(), 1):
        if stop.is_set():
            raise InterruptedError

        def tick(value, n=i):
            if stop.is_set():
                raise InterruptedError
            report(
                label=f"本机听写 {n}/{total} · {value}% · 已完成 {saved} 条，可继续检索",
                value=value,
            )

        tick(0)
        try:
            if isinstance(track, Path):
                if track.is_symlink() or not track.is_file():
                    raise audio_index.Skip
                source = "local"
                times = timing.transcribe(track, tick, stop=stop.is_set)
                duration = shelf["items"][key]["duration"]
                if duration and times and times[-1]["end"] > duration + 2:
                    _save_audio(key, [], "本机资料与作品时长不符，请核对后重试")
                    continue
            else:
                source = "combined" if track.combined else "audio"
                times = audio_index.process(track, tick, stop.is_set)
        except InterruptedError:
            raise
        except audio_index.Pause:
            return f"音轨访问受限，已停止。保留 {saved} 条听写，稍后可重新同步。", True
        except Exception:
            # Avoid disclosing signed URLs through exception messages.
            _save_audio(key, [], "音轨或转写暂不可用，可在下次同步时重试")
            failures += 1
            if failures >= 3:
                return (
                    f"连续三条未能处理，已暂停。保留 {saved} 条听写，请检查网络和模型。",
                    True,
                )
            continue
        failures = 0
        screen = None
        if (
            not times
            and isinstance(track, Path)
            and not shelf["items"][key].get("screen")
            and screen_text.enabled()
        ):
            report(label=f"本机视频没有有效语音，正在检查画面文字 {i}/{total}")
            try:
                screen = screen_text.scan(track, duration, stop.is_set)
            except InterruptedError:
                raise
            except Exception:
                # A missing compiler, codec or unsupported frame should not stop the queue.
                screen = None
        if screen:
            _save_audio(key, [], "未识别到有效中文语音", source, screen=screen)
            visual += 1
        else:
            _save_audio(key, times, "" if times else "未识别到有效中文语音", source)
        saved += bool(times)
    tail = "，其余没有可识别语音或暂不可用" if saved < total else ""
    extra = f"另有 {visual} 条已定位画面文字。" if visual else ""
    return f"听写完成 {saved}/{total} 条{tail}。{extra}", False


def _recover_audio(candidates, remaining):
    count = Counter()
    failures = 0
    interrupted = False

    def receive(key, track, note):
        nonlocal failures, remaining, interrupted
        if stop.is_set():
            raise InterruptedError
        count["checked"] += 1
        if not track:
            _save_audio(key, [], note)
            count["skipped"] += 1
        elif track.combined:
            count["skipped"] += 1
        elif track.size > remaining:
            count["deferred"] += 1
        else:
            remaining -= track.size
            _, bad = _listen({key: track})
            if shelf["items"][key]["times"]:
                count["saved"] += 1
                failures = 0
            elif "暂不可用" in shelf["items"][key].get("indexStatus", ""):
                failures += 1
                count["failed"] += 1
            elif bad:
                count["failed"] += 1
            else:
                count["empty"] += 1
                failures = 0
            if bad or failures >= 3:
                interrupted = True
                return False
        report(
            label=f"补查独立音轨 {count['checked']}/{len(candidates)} · 已完成 {count['saved']} 条"
        )
        return remaining > 0

    report(label=f"正在复核 {len(candidates)} 条旧清单的独立音轨", recovering=True)
    try:
        browser_session.recover(
            DATA,
            candidates,
            stop.is_set,
            receive,
            profile_tag=shelf.get("profileTag", ""),
        )
    except audio_index.Pause:
        interrupted = True
    finally:
        report(recovering=False)
    msg = f"补查 {count['checked']} 条 · 新增时间字幕 {count['saved']} 条 · 跳过 {count['skipped']} 条"
    if count["failed"]:
        msg += f" · 未成功 {count['failed']} 条"
    if count["empty"]:
        msg += f" · 未识别到语音 {count['empty']} 条"
    if count["deferred"]:
        msg += f" · 超预算 {count['deferred']} 条"
    if interrupted:
        msg += " · 暂停补查，请检查原站访问权限或本机模型。"
    return msg, interrupted


def _sync(
    listen,
    *,
    combined=False,
    budget_mb=1000,
    local_only=False,
    track_limit=0,
    recover=False,
    automatic=False,
):
    tracks = indexing.Tracks(combined) if listen and not local_only else None
    if not local_only:
        source = browser_session.COLLECTION_SOURCE
        if shelf.get("collectionSource", source) != source:
            raise douyin.SyncError("请使用已关联原收藏来源的完整启动器。已保留原清单。")
        live = browser_session.sync(
            DATA,
            lambda n: report(label=f"已读取 {n} 条收藏"),
            stop.is_set,
            audio=tracks,
        )
        check(live.get("status") == "end" and live.get("items"), "清单不完整")
        if live.get("source", "builtin") != source:
            raise douyin.SyncError("收藏来源已变化，已保留原清单。")
        known = shelf.get("profileTag")
        if known and live.get("profileTag") != known:
            raise douyin.SyncError(
                "未能核对原账号或账号已变化，已保留原清单并暂停。请确认独立窗口中的抖音号。"
            )
        rows = [catalog.normalize(x) for x in live["items"]]
        incoming = {x["id"]: x for x in rows}
        if tracks:
            tracks = {k: t for k, t in tracks.items() if k in incoming}
    else:
        incoming = dict(shelf["items"])
    # Backfill never changes which items the website returned.
    older = {}
    if recover and listen and not local_only and not track_limit:
        older = indexing.recovery_candidates(shelf, incoming)
    scope = {**incoming, **older}
    matches = indexing.match(scope, movie_for, stop.is_set)
    with lock:
        if stop.is_set():
            raise InterruptedError
        update = copy.deepcopy(shelf)
        if not local_only:
            catalog.merge(
                update, {k: (x, {}) for k, x in incoming.items()}, online=True
            )
            update["collectionSource"] = source
            if live.get("profileTag"):
                update["profileTag"] = live["profileTag"]
            indexing.record_sync(update, incoming, live["at"])
            review = indexing.sync_review(update)
            for k, x in incoming.items():
                row = update["items"][k]
                if row["times"]:
                    continue
                if row.get("indexStatus") == "未识别到有效中文语音":
                    # Do not fetch the same music-only audio every twelve hours.
                    # Manual listening and newly supplied local captions still work.
                    same = row["duration"] == shelf["items"][k]["duration"]
                    if automatic and tracks and same:
                        tracks.pop(k, None)
                    if row.get("screen") or (same and (automatic or not listen)):
                        continue
                row["indexStatus"] = x.get("indexStatus", "")
            indexing.remember_audio(update, incoming, tracks or {})
        queue, imported, deferred = indexing.plan(
            update,
            scope,
            matches,
            tracks or {},
            listen,
            budget_mb * 1_000_000,
            track_limit=track_limit,
        )
        if stop.is_set():
            raise InterruptedError
        _ready(matches, scope)
        commit(update)
        job.update(reading=False, rev=job["rev"] + 1)
    if local_only:
        msg = f"已匹配 {len(matches)} 条本机资料"
    else:
        count = sum(bool(x["chapters"]) for x in incoming.values())
        subtitle_count = sum(bool(x["times"]) for x in incoming.values())
        msg = f"本次读取 {review['received']} 条 · {count} 条带章节 · {subtitle_count} 条自带时间字幕"
        if review["pending"]:
            msg += (
                f" · 另有 {review['missing']} 条本次未读到，已保留"
                f" · 同步视图共 {review['retained']} 条"
            )
    if imported:
        msg += f" · 复用 {imported} 条本机字幕"
    if deferred:
        msg += f" · {deferred} 条超出本次条数或流量预算"
    check_missing = {
        k: row["duration"]
        for k, row in older.items()
        if k not in queue and not update["items"][k]["times"]
    }
    if not queue and not check_missing:
        return msg + (" · 无新增可听写作品" if listen else ""), False
    # Authorization failures stop further network requests, not other local work.
    remote = {k: v for k, v in queue.items() if not isinstance(v, Path)}
    local = {k: v for k, v in queue.items() if isinstance(v, Path)}
    error = False
    for label, batch in (("联网", remote), ("本机", local)):
        if batch:
            note, bad = _listen(batch)
            msg += " · " + label + note
            error |= bad
    remaining = budget_mb * 1_000_000 - sum(t.size for t in remote.values())
    if check_missing and remaining > 0 and not error and not stop.is_set():
        note, bad = _recover_audio(check_missing, remaining)
        msg += " · " + note
        error |= bad
    return msg, error


def configure(req):
    check(
        not job["busy"] and not player_status["busy"], "请先等当前任务结束或停止任务。"
    )
    preferences = indexing.settings(req, view["features"])
    commit(dict(shelf, auto=preferences))
    if preferences["enabled"]:
        launch("auto", [])
    return {"ok": True}


def schedule_once():
    with lock:
        if (
            not job["busy"]
            and not player_status["busy"]
            and not scheduler_exit.is_set()
            and indexing.due(indexing.options(shelf))
        ):
            launch("auto", [])


def _schedule():
    while not scheduler_exit.wait(30):
        schedule_once()


def launch(mode, items, *, combined=False, budget_mb=1000, track_limit=0):
    global job_thread
    check(not job["busy"], "已有任务运行中，请等它结束")
    syncing = mode in ("sync", "sync_audio", "auto")
    prefs = indexing.options(shelf)
    missing = missing_components()
    if mode in ("sync", "sync_audio"):
        check("sync" not in missing, "同步组件未就绪，请重新运行安装入口。")
    if syncing:
        check(not player_status["busy"], "请等原视频定位完成。")
    if mode in ("asr", "sync_audio"):
        check(
            "asr" not in missing and timing.available(),
            "请先安装转写依赖并配置本地模型",
        )
    job.update(
        busy=True,
        reading=syncing,
        value=0,
        error=False,
        label="请在独立窗口登录抖音，进入收藏页。" if syncing else "正在读取本地资料…",
    )
    stop.clear()

    def run():
        failed = True
        try:
            if mode == "auto":
                speech = prefs["speech"]
                if "sync" in missing:
                    raise douyin.SyncError(
                        "同步组件未就绪，自动索引已暂停。请重新运行安装入口。"
                    )
                if speech and ("asr" in missing or not timing.available()):
                    raise douyin.SyncError(
                        "本机听写模型不可用，自动索引已暂停，请检查模型设置。"
                    )
                msg, failed = _sync(
                    speech,
                    combined=prefs["combined"],
                    budget_mb=prefs["budgetMB"],
                    recover=prefs["recover"],
                    automatic=True,
                )
                report(label=msg, error=failed)
                return
            if mode == "local_index":
                msg, error = _sync(
                    "asr" not in missing and timing.available(), local_only=True
                )
                report(label=msg, error=error)
                return
            if syncing:
                if mode == "sync_audio":
                    msg, error = _sync(
                        True,
                        combined=combined,
                        budget_mb=budget_mb,
                        track_limit=track_limit,
                    )
                else:
                    msg, error = _sync(False)
                report(label=msg, error=error)
                return
            elif mode == "refresh":
                with lock:
                    refresh()
                msg = "已刷新本机资料"
            else:
                msg, error = _listen({key: movie_for(key) for key in items})
                report(label=msg, error=error)
                return
            report(label=msg, error=False)
        except Exception as e:
            if stop.is_set():
                info = "操作已停止，已保存的记录仍然保留。"
            elif isinstance(e, douyin.SyncError):
                info = str(e)
            elif syncing and job["reading"]:
                info = "同步没有完成，已保留旧清单。请检查网络和登录状态。"
            else:
                info = "无法读取本机资料，请检查文件和目录权限。"
            report(label=info, error=True)
        finally:
            with lock:
                if mode == "auto":
                    try:
                        auto = indexing.finished(prefs, failed or stop.is_set())
                        commit(dict(shelf, auto=auto))
                        if (
                            not auto["paused"]
                            and "search" not in missing
                            and not scheduler_exit.is_set()
                        ):
                            search_engine.prepare(DATA, view["items"])
                    except OSError:
                        shelf["auto"] = dict(prefs, paused=True)
                        refresh()
                        report(label="无法保存计划，自动索引已暂停。", error=True)
                if stop.is_set():
                    report(
                        label="本次索引已停止，保留已完成部分。"
                        + (" 自动计划已暂停。" if mode == "auto" else ""),
                        error=True,
                    )
                report(busy=False, reading=False, rev=job["rev"] + 1)

    job_thread = threading.Thread(target=run, daemon=True)
    job_thread.start()


def edit(req):
    check(isinstance(req, dict))
    action = req.get("action")
    ids = req.get("ids") or []
    check(
        isinstance(ids, list) and all(isinstance(k, str) and k in allrows for k in ids),
        "请先选择收藏",
    )
    if action == "cancel":
        stop.set()
        return {"ok": True}
    if action == "configure":
        return configure(req)
    if action in ("accept_sync", "restore_sync"):
        check(
            not job["busy"] and not player_status["busy"],
            "请先等当前任务结束或停止任务。",
        )
        updated = indexing.review_change(
            shelf, req.get("token"), accept=action == "accept_sync"
        )
        commit(updated)
        # A completed sync label may cite the count before this decision.
        if not job["error"]:
            job["label"] = ""
        job["rev"] += 1
        return {"ok": True, "syncReview": view["syncReview"]}
    if action == "retry_auto":
        check(indexing.options(shelf)["enabled"], "请先开启自动索引")
        launch("auto", [])
        return {"ok": True}
    if action == "local_index":
        launch("local_index", [])
        return {"ok": True}
    if action == "seek":
        check(len(ids) == 1)
        return open_original(ids[0], req.get("start"), req.get("end"))
    if action == "sync_audio":
        combined = req.get("combined", False)
        budget = req.get("budgetMB", 1000)
        check(
            type(combined) is bool and type(budget) is int and 100 <= budget <= 10000,
            "请检查本次流量和听写设置",
        )
        limit = req.get("trackLimit", 0)
        check(type(limit) is int and limit in (0, 1, 5, 10), "请检查联网条数")
        launch(action, ids, combined=combined, budget_mb=budget, track_limit=limit)
        return {"ok": True}
    if action in ("sync", "refresh", "asr"):
        if action == "asr":
            ids = [
                k
                for k in dict.fromkeys(ids)
                if allrows[k]["local"] and not allrows[k]["full"]
            ]
            check(ids, "请选有原片且尚未生成时间字幕的收藏")
        launch(action, ids)
        return {"ok": True}
    if action in ("demo", "import"):
        check(not job["busy"], "请等待当前任务结束")
        updated = copy.deepcopy(shelf)
        if action == "demo":
            updated["demo"] = True
            updated["state"]["by"].setdefault(DEMO_ID, {})["archive"] = False
            count = 1
        else:
            imported, folders = catalog.unpack(req.get("text"))
            catalog.merge(updated, imported, folders)
            count = len(imported)
        commit(updated)
        return {"ok": True, "count": count}
    changes = copy.deepcopy(shelf["state"])
    folders = changes["folders"]
    by = changes["by"]
    val = text(req.get("value"), 45)
    prev = text(req.get("old"), 45)
    if action in ("new", "rename", "remove"):
        if action != "new":
            check(prev in folders, "找不到文件夹")
        if action != "remove":
            check(val and val not in folders, "名称为空或已被使用")
        if action == "new":
            folders.append(val)
        else:
            if action == "remove":
                folders.remove(prev)
                val = ""
            else:
                folders[folders.index(prev)] = val
            for m in by.values():
                if m.get("folder") == prev:
                    m["folder"] = val
    else:
        check(ids)
        for key in ids:
            m = by.setdefault(key, {})
            if action in ("seen", "pin", "archive"):
                m[action] = bool(req.get("on"))
            elif action == "folder":
                check(not val or val in folders)
                m["folder"] = val
            elif action == "edit":
                check(not val or val in folders, "文件夹不存在")
                tags = [
                    s.strip()[:28]
                    for s in re.split("[,，、\\n]+", text(req.get("tags"), 500))
                    if s.strip()
                ]
                m.update(
                    note=text(req.get("note"), 2000),
                    tags=list(dict.fromkeys(tags))[:20],
                    folder=val,
                )
            elif action == "mark":
                a, b = float(req["start"]), float(req["end"])
                item = allrows[key]
                d = item["duration"] or max(
                    (
                        cue["end"]
                        for group in (
                            item["times"],
                            item["chapters"],
                            item.get("screen", []),
                            m.get("marks", []),
                        )
                        for cue in group
                    ),
                    default=0,
                )
                check(
                    math.isfinite(a)
                    and math.isfinite(b)
                    and 0 <= a < b <= max(d + 0.1, 0)
                    and item["kind"] == "video"
                    and (
                        item["local"]
                        or item["times"]
                        or item["chapters"]
                        or item.get("screen")
                        or m.get("marks")
                    ),
                    "请检查起止时间是否在视频内",
                )
                name = text(req.get("name"), 120)
                check(name, "给这段起个名字")
                marks = m.setdefault("marks", [])
                ident = req.get("mark")
                if ident:
                    check(any(z["id"] == ident for z in marks))
                found = next(
                    (
                        z
                        for z in marks
                        if z["id"] == ident
                        or (
                            not ident
                            and z["start"] == a
                            and z["end"] == b
                            and z["name"] == name
                        )
                    ),
                    None,
                )
                if found is None:
                    found = {"id": uuid.uuid4().hex[:12]}
                    marks.append(found)
                found.update(name=name, start=a, end=b)
            elif action == "unmark":
                m["marks"] = [z for z in m.get("marks", []) if z["id"] != req["mark"]]
            else:
                raise ValueError("无法识别操作")

    commit({**shelf, "state": changes})
    return {"state": changes}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def allowed(self):
        return (
            self.headers.get("Host") == HOST
            and self.headers.get("Origin", URL) == URL
            and self.headers.get("Sec-Fetch-Site") not in ("cross-site",)
        )

    def touch(self):
        # An open tab polls job status even if the user has left it idle.
        if self.path not in ("/health", "/api/job", "/api/player"):
            self.server.last_use = time.monotonic()

    def header(self, kind, n, status=200, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(n))
        self.send_header(
            "Cache-Control",
            "private, max-age=3600" if kind == "image/jpeg" else "no-store",
        )
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'none'",
        )
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def send(self, content, kind="application/json; charset=utf-8", status=200):
        if not isinstance(content, bytes):
            content = json.dumps(content, ensure_ascii=False).encode()
        self.header(kind, len(content), status)
        if self.command != "HEAD":
            self.wfile.write(content)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlsplit(self.path).path
        try:
            if not self.allowed() and not (
                path == "/"
                and self.headers.get("Host") == HOST
                and self.headers.get("Sec-Fetch-Mode") == "navigate"
            ):
                return self.send({}, status=403)
            self.touch()
            if path in ("/", "/app.js", "/search.js", "/style.css"):
                name = "index.html" if path == "/" else path[1:]
                mime = {
                    "js": "application/javascript",
                    "html": "text/html",
                    "css": "text/css",
                }[name.split(".")[-1]]
                return self.send((HERE / name).read_bytes(), mime + "; charset=utf-8")
            if path == "/health":
                return self.send(
                    dict(
                        app="shimiao-community-v1",
                        skill=1,
                        background=getattr(self.server, "background", False),
                        library=library_id(),
                    )
                )
            if path.startswith("/api/"):
                if self.headers.get("X-Shimiao") != "1":
                    return self.send({}, status=403)
                with lock:
                    if path == "/api/list":
                        body = dict(**view, state=shelf["state"], job=job.copy())
                    elif path == "/api/export":
                        body = catalog.export(shelf)
                    elif path == "/api/player":
                        body = player_status.copy()
                    elif path == "/api/job":
                        body = job.copy()
                    else:
                        return self.send({}, status=404)
                return self.send(body)
            route = re.fullmatch("/(video|thumb)/([0-9]+)", path)
            if not route:
                return self.send({}, status=404)
            kind, key = route.groups()
            with lock:
                check_key = allrows.get(key, {}).get("local")
                file = movie_for(key) if check_key else None
            if not file or file.is_symlink():
                return self.send({}, status=404)
            if kind == "thumb":
                dest = DATA / "thumbs" / (key + ".jpg")
                with thumbslots:
                    if not dest.exists():
                        if not FF:
                            return self.send({}, status=404)
                        ff = FF
                        cp = subprocess.run(
                            [
                                str(ff),
                                "-loglevel",
                                "error",
                                "-nostdin",
                                "-threads",
                                "2",
                                "-ss",
                                "0.6",
                                "-protocol_whitelist",
                                "file",
                                "-f",
                                "mov",
                                "-i",
                                str(file),
                                "-frames:v",
                                "1",
                                "-vf",
                                "scale=300:168:force_original_aspect_ratio=increase,crop=300:168",
                                "-q:v",
                                "5",
                                "-f",
                                "image2pipe",
                                "-vcodec",
                                "mjpeg",
                                "-",
                            ],
                            capture_output=True,
                            timeout=14,
                        )
                        if not cp.stdout:
                            return self.send({}, status=404)
                        dest.write_bytes(cp.stdout)
                return self.send(dest.read_bytes(), "image/jpeg")
            n = Path(file).stat().st_size
            start = 0
            end = n - 1
            extra = {"Accept-Ranges": "bytes"}
            if self.headers.get("Range"):
                parts = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers["Range"])
                if not parts or not any(parts.groups()):
                    return self.send({}, status=416)
                a, b = parts.groups()
                if not a:
                    start = max(0, n - int(b))
                else:
                    start = int(a)
                    end = min(n - 1, int(b)) if b else n - 1
                if not 0 <= start <= end < n:
                    self.header("video/mp4", 0, 416, {"Content-Range": f"bytes */{n}"})
                    return
                extra["Content-Range"] = f"bytes {start}-{end}/{n}"
            size = end - start + 1
            self.header(
                "video/mp4", size, 206 if "Content-Range" in extra else 200, extra
            )
            if self.command == "HEAD":
                return
            with open(file, "rb") as f:
                f.seek(start)
                while size > 0:
                    block = f.read(min(size, 256 * 1024))
                    if not block:
                        break
                    self.wfile.write(block)
                    size -= len(block)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self.send({}, status=500)

    def do_POST(self):
        if not self.allowed() or self.headers.get("X-Shimiao") != "1":
            return self.send({}, status=403)
        try:
            n = int(self.headers.get("Content-Length", 0))
            check(n > 0)
            self.touch()
            if self.path == "/api/skill-release" and getattr(
                self.server, "background", False
            ):
                with lock:
                    if job["busy"] or player_status["busy"]:
                        return self.send({}, status=409)
                    self.server.retire = True
                return self.send({})
            if self.path == "/api/skill":
                check(n <= 8192)
                req = json.loads(self.rfile.read(n))
                with lock:
                    rows = view["items"]
                    meta = shelf["state"]["by"]
                result = agent_search.handle(
                    req,
                    rows,
                    meta,
                    lambda q, ids: search_engine.search(
                        DATA, rows, q, ids, timed_only=req.get("kind") == "timed"
                    ),
                )
                with lock:
                    if view["items"] is not rows:
                        result = dict(state="building", hits=[])
            elif self.path == "/api/semantic":
                check(n <= 4 * 1024**2, "检索范围过大")
                req = json.loads(self.rfile.read(n))
                check(isinstance(req, dict))
                query, ids = req.get("q"), req.get("ids")
                check(isinstance(query, str) and 0 < len(query.strip()) <= 120)
                check(isinstance(ids, list) and all(isinstance(k, str) for k in ids))
                with lock:
                    rows = view["items"]
                    check(all(k in allrows for k in ids), "清单已更新，请刷新页面。")
                result = search_engine.search(DATA, rows, query.strip(), ids)
                with lock:
                    if view["items"] is not rows:
                        result = dict(state="building", done=0, total=0, hits=[])
            elif self.path == "/api/update":
                check(
                    n <= 80 * 1024**2,
                    "备份过大，请关闭服务后用 python server.py --restore 文件名 导入",
                )
                data = json.loads(self.rfile.read(n))
                with lock:
                    result = edit(data)
            else:
                match = re.fullmatch("/api/attach/(movie|sub)/([0-9]{8,22})", self.path)
                check(match)
                kind, key = match.groups()
                with lock:
                    check(
                        key in allrows and not job["busy"],
                        "未找到收藏或有其他任务进行中",
                    )
                    d = allrows[key]
                if kind == "sub":
                    check(n < 8_000_000 and not d["full"], "已有完整字幕或文件过大")
                    rows = parse_sub(self.rfile.read(n))
                    with lock:
                        check(
                            not allrows[key]["full"] and not job["busy"],
                            "已有关联字幕或正在处理",
                        )
                        if allrows[key]["local"]:
                            check(
                                rows[-1]["start"] < allrows[key]["duration"] + 0.5,
                                "字幕时间超过原片长度",
                            )
                        update = copy.deepcopy(shelf)
                        update["items"][key]["times"] = rows
                        commit(update)
                else:
                    check(
                        not d["local"]
                        and 16 <= n <= 3 * 1024**3
                        and d["kind"] == "video",
                        "原片已在库中，或文件大小超出 3 GB",
                    )
                    dest = movie_for(key)
                    tmp = dest.with_suffix("." + secrets.token_hex(8) + ".part")
                    try:
                        with tmp.open("xb") as out:
                            while n > 0:
                                block = self.rfile.read(min(n, 512 * 1024))
                                check(block, "文件不完整")
                                out.write(block)
                                n -= len(block)
                        with tmp.open("rb") as reader:
                            check(
                                reader.read(12)[4:8] == b"ftyp"
                                and catalog.duration(tmp) > 0,
                                "请选择可播放的 MP4 视频",
                            )
                        with lock:
                            check(
                                not dest.exists() and not job["busy"],
                                "已有文件或正在处理",
                            )
                            cues = allrows[key]["times"]
                            check(
                                not cues
                                or cues[-1]["start"] < catalog.duration(tmp) + 0.5,
                                "请检查视频是否匹配已关联的字幕",
                            )
                            tmp.replace(dest)
                            refresh()
                    finally:
                        tmp.unlink(missing_ok=True)
                result = {"ok": True}
            self.send(result)
        except (ConnectionResetError, BrokenPipeError):
            pass
        except (KeyError, ValueError, TypeError) as ex:
            self.send(
                {
                    "error": str(ex)
                    if type(ex) is ValueError
                    else "请检查输入格式或文件编码"
                },
                status=400,
            )
        except Exception:
            self.send({"error": "保存失败，请检查本机磁盘和权限"}, status=500)


def serve(open_browser, *, background=False):
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        raise SystemExit(
            f"本机端口 {PORT} 不可用。请关闭占用该端口的程序。"
            "如需并行运行拾秒，请分别设置不同的 SHIMIAO_DATA 和 SHIMIAO_PORT。"
        ) from None
    with srv:
        if background:
            srv.background = True
            srv.retire = False
            srv.last_use = time.monotonic()
            srv.timeout = 0.5
            try:
                while not srv.retire:
                    srv.handle_request()
                    if time.monotonic() - srv.last_use > 900 and not (
                        job["busy"] or player_status["busy"]
                    ):
                        break
            finally:
                search_engine.close()
                browser_session.shutdown()
            return
        print("拾秒已启动", URL, "· 在本窗口按 Control + C 退出", flush=True)
        scheduler_exit.clear()
        schedule_once()
        if not job["busy"] and os.environ.get("SHIMIAO_LOCAL_AUTO") == "1":
            with lock:
                launch("local_index", [])
        timer = threading.Thread(target=_schedule, daemon=True, name="index-timer")
        timer.start()
        if open_browser:
            webbrowser.open(URL)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            scheduler_exit.set()
            timer.join()
            stop.set()
            search_engine.close()
            browser_session.shutdown()
            if job_thread is not None:
                job_thread.join()


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description="拾秒 · 本机收藏夹")
    mode = cli.add_mutually_exclusive_group()
    mode.add_argument(
        "--skill",
        action="store_true",
        help="仅按需启动已有库，暂停自动任务，闲置 15 分钟退出",
    )
    mode.add_argument("--open", action="store_true", help="在默认浏览器中打开")
    mode.add_argument(
        "--restore", type=Path, metavar="FILE", help="合并本机备份文件，然后退出"
    )
    args = cli.parse_args()
    os.umask(0o077)
    if args.skill and not DB.is_file():
        cli.exit(1, "尚未建立拾秒资料库，请先导入或同步收藏。\n")
    with data_lock(DATA, handoff=not args.skill):
        init(background=args.skill)
        if args.restore:
            restored = edit(
                {
                    "action": "import",
                    "text": args.restore.read_text(encoding="utf-8-sig"),
                }
            )
            print("已合并", restored["count"], "条收藏")
        else:
            serve(args.open, background=args.skill)
