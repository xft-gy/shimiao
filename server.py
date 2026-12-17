"""Shimiao • single-user, loopback-only video library."""

from __future__ import annotations

import copy
import importlib.util
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import threading
import uuid
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import catalog
import douyin
import timing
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
job = {"busy": False, "label": "", "value": 0, "error": False, "rev": 0}
lock = threading.RLock()
stop = threading.Event()
thumbslots = threading.Semaphore(2)
shelf = {}
allrows = {}
view = {}


@contextmanager
def data_lock(directory: Path):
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
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise SystemExit(
                "无法锁定数据目录。请关闭使用此目录的拾秒服务或恢复任务，"
                "并确认文件系统支持文件锁。"
            ) from None
        # 正常关闭和进程异常退出时，操作系统都会释放文件锁。
        yield


def init():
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
    refresh()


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


def refresh():
    online = set(shelf["synced"])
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
        row.update(
            demo=demo,
            live=key in online,
            local=False,
            full=bool(row["times"]),
            hasText=bool(row["times"] or row["transcript"]),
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
        features=dict(
            sync=importlib.util.find_spec("playwright") is not None,
            asr=timing.available(),
            thumb=bool(FF),
        ),
    )


def report(**fields):
    with lock:
        job.update(**fields)


def launch(mode, items):
    check(not job["busy"], "已有任务运行中，请等它结束")
    if mode == "asr":
        check(timing.available(), "请先安装转写依赖并配置本地模型")
    job.update(
        busy=True,
        value=0,
        error=False,
        label="请在独立窗口登录抖音，进入收藏页。"
        if mode == "sync"
        else "正在读取本地资料…",
    )
    stop.clear()

    def run():
        try:
            if mode == "sync":
                live = douyin.fetch(
                    DATA, lambda n: report(label=f"已读取 {n} 条收藏"), stop.is_set
                )
                check(live.get("status") == "end" and live.get("items"), "清单不完整")
                rows = [catalog.normalize(x) for x in live["items"]]
                with lock:
                    if stop.is_set():
                        raise InterruptedError
                    update = copy.deepcopy(shelf)
                    catalog.merge(update, {x["id"]: (x, {}) for x in rows}, online=True)
                    update.update(synced=[x["id"] for x in rows], at=live["at"])
                    commit(update)
                msg = f"同步完成 · 抖音返回 {len(rows)} 条"
            elif mode == "refresh":
                with lock:
                    refresh()
                msg = "已刷新本机资料"
            else:
                saved = 0
                for n, key in enumerate(items):
                    if stop.is_set():
                        break

                    def tick(value, n=n):
                        if stop.is_set():
                            raise InterruptedError
                        report(
                            label=f"本机转写 {n + 1}/{len(items)} · {value}%",
                            value=value,
                        )

                    try:
                        times = timing.transcribe(movie_for(key), tick)
                    except (RuntimeError, OSError, ValueError):
                        continue
                    if times and not stop.is_set():
                        with lock:
                            update = copy.deepcopy(shelf)
                            update["items"][key]["times"] = times
                            commit(update)
                        saved += 1
                msg = f"本机转写已完成 {saved}/{len(items)} 条"
                if saved != len(items):
                    msg += "，其余已停止、无语音或无法处理"
            report(label=msg, error=False)
        except Exception as e:
            if stop.is_set():
                info = "操作已停止，已保存的记录仍然保留。"
            elif isinstance(e, douyin.SyncError):
                info = str(e)
            elif mode == "sync":
                info = "同步没有完成，已保留旧清单。请检查网络和登录状态。"
            else:
                info = "无法读取本机资料，请检查文件和目录权限。"
            report(label=info, error=True)
        finally:
            report(busy=False, rev=job["rev"] + 1)

    threading.Thread(target=run, daemon=True).start()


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
                d = allrows[key]["duration"]
                check(
                    math.isfinite(a)
                    and math.isfinite(b)
                    and 0 <= a < b <= max(d + 0.1, 0)
                    and allrows[key]["local"],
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
            if path in ("/", "/app.js", "/search.js", "/style.css"):
                name = "index.html" if path == "/" else path[1:]
                mime = {
                    "js": "application/javascript",
                    "html": "text/html",
                    "css": "text/css",
                }[name.split(".")[-1]]
                return self.send((HERE / name).read_bytes(), mime + "; charset=utf-8")
            if path == "/health":
                return self.send({"app": "shimiao-community-v1"})
            if path.startswith("/api/"):
                if self.headers.get("X-Shimiao") != "1":
                    return self.send({}, status=403)
                with lock:
                    if path == "/api/list":
                        body = dict(**view, state=shelf["state"], job=job.copy())
                    elif path == "/api/export":
                        body = catalog.export(shelf)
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
            if self.path == "/api/update":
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


def serve(open_browser):
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        raise SystemExit(
            f"本机端口 {PORT} 不可用。请关闭占用该端口的程序。"
            "如需并行运行拾秒，请分别设置不同的 SHIMIAO_DATA 和 SHIMIAO_PORT。"
        ) from None
    with srv:
        print("拾秒已启动", URL, "· 在本窗口按 Control + C 退出", flush=True)
        if open_browser:
            webbrowser.open(URL)
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            stop.set()


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description="拾秒 · 本机收藏夹")
    cli.add_argument("--open", action="store_true", help="在默认浏览器中打开")
    cli.add_argument(
        "--restore", type=Path, metavar="FILE", help="合并本机备份文件，然后退出"
    )
    args = cli.parse_args()
    os.umask(0o077)
    with data_lock(DATA):
        init()
        if args.restore:
            restored = edit(
                {
                    "action": "import",
                    "text": args.restore.read_text(encoding="utf-8-sig"),
                }
            )
            print("已合并", restored["count"], "条收藏")
        else:
            serve(args.open)
