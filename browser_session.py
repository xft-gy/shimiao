"""所有同步 Playwright 对象只在一个线程内创建、调用和释放。"""

from __future__ import annotations

import atexit
import threading
from concurrent.futures import Future
from contextlib import ExitStack, suppress
from queue import Empty, Queue

import douyin
import player

COLLECTION_SOURCE = "builtin"


class _Session(threading.Thread):
    def __init__(self):
        super().__init__(name="shimiao-browser", daemon=True)
        self.jobs = Queue()
        self.stopping = threading.Event()
        self.stack = ExitStack()
        self.context = self.page = self.data = None

    def close_browser(self):
        self.context = self.page = self.data = None
        with suppress(Exception):  # 也可能是用户已关闭浏览器
            self.stack.close()

    def check_browser(self):
        if self.context is None:
            return
        try:
            # 同步 API 等待队列时不会派发关闭事件。先让浏览器处理事件，再复用。
            self.context.pages[0].wait_for_timeout(1)
            if self.context.pages:
                return
        except Exception:
            pass
        self.close_browser()

    def run(self):
        try:
            while True:
                try:
                    job = self.jobs.get(timeout=1 if self.context else None)
                except Empty:
                    self.check_browser()
                    continue
                if job is None:
                    return
                future, call, data = job
                try:
                    if self.stopping.is_set():
                        raise douyin.SyncError("拾秒正在退出。")
                    self.check_browser()
                    if self.context and data != self.data:
                        self.close_browser()
                    future.set_result(call(self))
                except Exception as exc:
                    future.set_exception(exc)
                finally:
                    # Drop completed job closures while idle, including ephemeral tracks.
                    del job, call, future
        finally:
            self.close_browser()

    def video_page(self, data):
        if self.context is None:
            from playwright.sync_api import sync_playwright

            try:
                pw = self.stack.enter_context(sync_playwright())
                self.context = douyin.open_context(pw, data)
                self.stack.callback(self.context.close)
                self.data = data
                self.page = next(iter(self.context.pages), None)
            except Exception:
                self.close_browser()
                raise
        if self.page is None or self.page.is_closed():
            self.page = self.context.new_page()
        return self.page


_lock = threading.Lock()
_worker = None


def _call(data, call):
    global _worker
    with _lock:
        if _worker is None or not _worker.is_alive():
            _worker = _Session()
            _worker.start()
        if _worker.stopping.is_set():
            raise douyin.SyncError("拾秒正在退出。")
        future = Future()
        _worker.jobs.put((future, call, data))
    return future.result()


def sync(data, progress, stop, audio=None):
    """首次同步由 fetch 自行打开关闭浏览器，播放期间同步借用同一登录环境。"""
    return _call(
        data,
        lambda worker: douyin.fetch(
            data,
            progress,
            lambda: worker.stopping.is_set() or stop(),
            audio=audio,
            context=worker.context,
        ),
    )


def seek(data, key, start, end=None):
    """在专用播放页定位，保留页面让用户回看。"""

    def play(worker):
        return player.seek(
            worker.video_page(data), key, start, end, worker.stopping.is_set
        )

    try:
        return _call(data, play)
    except douyin.SyncError as exc:
        message = str(exc)
    except ImportError:
        message = "请安装 Playwright 和 Chromium 后再试。"
    except Exception:
        message = "无法打开抖音播放器，请检查独立浏览器安装与登录状态。"
    return {"ok": False, "message": message, "actual": None}


@atexit.register
def shutdown():
    """停止排队并通知进行中的同步或定位，等待专用线程释放浏览器。"""
    with _lock:
        worker = _worker
        if worker and not worker.stopping.is_set():
            worker.stopping.set()
            worker.jobs.put(None)
    if worker and worker is not threading.current_thread():
        worker.join()


def recover(data, candidates, stop, consume, *, profile_tag=""):
    """One temporary page per batch. Leave any manually opened player untouched."""
    import audio_index
    import audio_recovery

    def work(worker):
        def canceled():
            return stop() or worker.stopping.is_set()

        temporary = worker.context is None
        page = None
        try:
            if temporary:
                page = worker.video_page(data)
            else:
                page = worker.context.new_page()
            if profile_tag:
                # A different or expired login must not be used for old work IDs.
                douyin._check_stop(canceled)
                page.goto(
                    "https://www.douyin.com/user/self",
                    wait_until="commit",
                    timeout=20000,
                )
                for _ in range(24):
                    douyin._check_stop(canceled)
                    current = douyin._profile(page, data)
                    if current:
                        break
                    page.wait_for_timeout(250)
                if current != profile_tag:
                    raise douyin.SyncError(
                        "补查窗口与原收藏账号不一致或无法核对，已暂停补查。"
                    )
            for key, duration in candidates.items():
                douyin._check_stop(canceled)
                track, note = audio_recovery.lookup(page, key, duration, canceled)
                if not consume(key, track, note):
                    break
        finally:
            if temporary:
                worker.close_browser()
            elif page is not None:
                with suppress(Exception):
                    page.close()

    try:
        return _call(data, work)
    except (audio_index.Pause, douyin.SyncError, InterruptedError):
        raise
    except Exception:
        raise douyin.SyncError("补查原作品中断，已保存完成的字幕。") from None
