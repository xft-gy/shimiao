"""用户主动打开自己的抖音收藏页时，读取该页面正常加载的清单。"""

from __future__ import annotations

import audio_index
import catalog
import indexing
import hashlib
import math
import os
import re
import time
from collections import deque
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

_HOME = "https://www.douyin.com/user/self?showTab=favorite_collection"
_COLLECTION_PATH = "/aweme/v1/web/aweme/listcollection"
_LIMIT = 3500
_INCOMPLETE = "收藏列表不完整或页面格式已变化，请稍后重试。"
_LOGIN = "未能读取收藏，请在打开的抖音窗口中完成登录或验证，进入我的收藏。"


class SyncError(Exception):
    """可以直接展示给用户的同步错误，不包含原始响应、网址或会话信息。"""


def _text(value: object, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    # 保留原文和表情，移除控制字符、孤立代理码及双向文本覆盖指令。
    value = re.sub(
        r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\u202a-\u202e\u2066-\u2069]", " ", value
    )
    return " ".join(value.split())[:limit]


def _item(raw: object) -> dict:
    if not isinstance(raw, dict):
        raise SyncError(_INCOMPLETE)
    ident = raw.get("aweme_id")
    if type(ident) not in (str, int) or not re.fullmatch(r"[0-9]{8,22}", str(ident)):
        raise SyncError(_INCOMPLETE)

    author = raw.get("author")
    video = raw.get("video")
    ms = raw.get("duration") or (
        video.get("duration") if isinstance(video, dict) else None
    )
    try:
        duration = float(ms) / 1000 if type(ms) in (str, int, float) else 0
    except (ValueError, OverflowError):
        duration = 0

    kind = "video"
    if raw.get("article_info"):
        kind = "article"
    elif (
        raw.get("images")
        or raw.get("image_post_info")
        or raw.get("aweme_type") in (68, 150, "68", "150")
    ):
        kind = "image"

    result = {
        "id": str(ident),
        "title": _text(raw.get("desc"), 1800) or _text(raw.get("item_title"), 1800),
        "author": _text(author.get("nickname"), 110)
        if isinstance(author, dict)
        else "",
        "kind": kind,
        "duration": duration if math.isfinite(duration) and duration > 0 else 0,
    }

    if kind == "video":
        result.update(catalog.web_text(raw, result["duration"]))
    return result


def _cursor(value: object) -> str:
    if type(value) not in (str, int) or not re.fullmatch(r"[0-9]{1,32}", str(value)):
        raise SyncError(_INCOMPLETE)
    return str(value)


class _Collection:
    """所有分页先留在内存里，只有确认末页后才可交给调用方保存。"""

    def __init__(self, audio=None):
        self.audio = audio
        self.items: dict[str, dict] = {}
        self.expected = "0"
        self.seen = {"0"}
        self.cursor_in_url = False

    def add(self, body: object, requested: str | None) -> bool:
        # 有些请求未把游标放进网址。若第一页带了，此后不能无故缺失。
        if requested is not None:
            self.cursor_in_url = True
        if self.cursor_in_url and requested != self.expected:
            raise SyncError("收藏分页顺序异常，请重新打开收藏页后再试。")
        if not isinstance(body, dict) or type(body.get("status_code")) is not int:
            raise SyncError(_INCOMPLETE)
        if body["status_code"] != 0:
            raise SyncError(_LOGIN)
        more = body.get("has_more")
        if type(more) not in (str, int, bool) or more not in (0, 1, "0", "1"):
            raise SyncError(_INCOMPLETE)
        last = more in (0, "0")
        if "aweme_list" not in body:
            raise SyncError(_INCOMPLETE)
        rows = body["aweme_list"]
        # 某些清单最后会额外收到一个明确标记结束的空页。
        if last and (rows is None or rows == []):
            if not self.items:
                raise SyncError(
                    "收藏列表为空，未替换本地清单。请确认登录账号和收藏内容。"
                )
            return True
        if not isinstance(rows, list) or not rows:
            raise SyncError(_INCOMPLETE)

        before = len(self.items)
        for row in rows:
            item = _item(row)
            key = item["id"]
            previous = self.items.get(key)
            if previous:
                if previous["kind"] != item["kind"]:
                    raise SyncError(_INCOMPLETE)
                for name in ("chapters", "times", "indexSource"):
                    if item.get(name) and not previous.get(name):
                        previous[name] = item[name]
                item = previous
            if item["kind"] == "video":
                track, reason = audio_index.select(
                    row,
                    item["duration"],
                    combined=getattr(self.audio, "combined", False),
                )
                if item.get("times"):
                    if self.audio is not None:
                        self.audio.pop(key, None)
                    item.pop("indexStatus", None)
                elif track is None:
                    if self.audio is not None:
                        self.audio.pop(key, None)
                    item["indexStatus"] = reason
                elif self.audio is not None:
                    # A later page cannot reinstate a track vetoed earlier in this batch.
                    if not previous or key in self.audio:
                        self.audio[key] = track
                elif not previous:
                    item["indexStatus"] = "下次同步时可选本机听写"
            self.items.setdefault(key, item)
            if len(self.items) > _LIMIT:
                raise SyncError(f"本次读取超过 {_LIMIT} 条，已停止同步并保留旧清单。")
        if len(self.items) == before:
            raise SyncError("收藏分页重复，已停止同步。")
        if not last:
            self.expected = _cursor(body.get("cursor"))
            if self.expected in self.seen:
                raise SyncError("收藏分页停滞，已停止同步。")
            self.seen.add(self.expected)
        return last


def _official(url: str, path: str) -> bool:
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and (
            parts.netloc in ("www.douyin.com", "douyin.com")
            # Only the collection response can come from this additional host.
            or (path == _COLLECTION_PATH and parts.netloc == "www-hj.douyin.com")
        )
        and parts.path.rstrip("/") == path
    )


def _check_stop(stop: Callable[[], bool]) -> None:
    if stop():
        raise SyncError("已取消同步。")


def _consume(collection: _Collection, request) -> bool | None:
    """处理一条已完成的请求。返回 None 表示仍在等待用户登录。"""
    response = request.response()
    if response is None or request.failure:
        raise SyncError("收藏页加载中断，请检查网络后重试。")
    if response.status == 429:
        raise SyncError("平台提示访问频繁，本次已停止，请稍后再试。")
    if response.status in (401, 403) and not collection.items:
        return None
    if response.status != 200:
        raise SyncError("收藏页暂时不可用，请稍后再试。")
    try:
        body = response.json()
    except ValueError:
        raise SyncError(_INCOMPLETE) from None
    if (
        not collection.items
        and isinstance(body, dict)
        and type(body.get("status_code")) is int
        and body["status_code"] != 0
    ):
        return None
    cursors = parse_qs(urlsplit(request.url).query, keep_blank_values=True).get(
        "cursor", []
    )
    if len(cursors) > 1:
        raise SyncError(_INCOMPLETE)
    return collection.add(body, _cursor(cursors[0]) if cursors else None)


def _back_to_favorites(page):
    """After a successful sign-in Douyin can redirect to another tab of /self."""
    if not _official(page.url, "/user/self"):
        return False
    if parse_qs(urlsplit(page.url).query).get("showTab") == ["favorite_collection"]:
        return False
    if not hasattr(page, "locator"):
        return False
    try:
        return (
            page.evaluate(r"""() => {
            const header = document.body.innerText.slice(0, 800);
            return /(?:^|\s)抖音号\s*[:：]\s*[\w.-]{2,64}(?=\s|$)/.test(header) &&
                   !/(安全验证|登录验证|扫码登录|验证码登录|请完成验证|拖动滑块)/.test(header) &&
                   !document.querySelector('dialog[open], [aria-modal=true], iframe[src*=captcha]');
        }""")
            is True
        )
    except Exception:
        return False


def _read(
    page, progress: Callable[[int], None], stop: Callable[[], bool], audio=None
) -> list[dict]:
    collection = _Collection(audio)
    pending = deque()

    def observe(request):
        if _official(request.url, _COLLECTION_PATH) and _official(
            page.url, "/user/self"
        ):
            pending.append(request)

    # 在请求结束后再解析，避免在响应头到达时阻塞浏览器事件循环。
    page.on("requestfinished", observe)
    page.on("requestfailed", observe)
    page.goto(_HOME, wait_until="commit", timeout=20000)
    start = updated = time.monotonic()
    next_scroll = math.inf
    check_return = start + 4
    while True:
        _check_stop(stop)
        if page.is_closed():
            raise SyncError("抖音窗口已关闭，同步已取消。")
        if collection.items and not _official(page.url, "/user/self"):
            raise SyncError("已离开个人收藏页，同步已停止。")
        while pending:
            before = len(collection.items)
            last = _consume(collection, pending.popleft())
            if last is None:
                continue
            if len(collection.items) > before:
                progress(len(collection.items))
            _check_stop(stop)
            if last:
                return list(collection.items.values())
            updated = time.monotonic()
            next_scroll = updated + 2.5

        now = time.monotonic()
        if not collection.items and now - start >= 180:
            raise SyncError(_LOGIN)
        if not collection.items and now >= check_return:
            check_return = now + 3
            if _back_to_favorites(page):
                _check_stop(stop)
                check_return = math.inf
                page.goto(_HOME, wait_until="commit", timeout=20000)
        if now - start >= 480 or (collection.items and now - updated >= 32):
            raise SyncError("等待收藏分页超时，未替换本地清单。")
        if now >= next_scroll:
            # 仅滚动页面，由官网决定是否加载下一页。
            page.evaluate("""() => {
                const list = document.querySelector('.route-scroll-container');
                if (list) list.scrollTo(0, list.scrollHeight);
            }""")
            next_scroll = now + 8
        page.wait_for_timeout(250)


def open_context(playwright, data: Path):
    profile = data / "douyin-profile"
    if profile.is_symlink():
        raise SyncError("独立浏览器目录不能是符号链接。")
    profile.mkdir(parents=True, mode=0o700, exist_ok=True)
    try:
        options = (
            {"channel": "chrome"} if os.environ.get("SHIMIAO_USE_CHROME") == "1" else {}
        )
        return playwright.chromium.launch_persistent_context(
            user_data_dir=str(profile.resolve()),
            headless=False,
            accept_downloads=False,
            **options,
        )
    except Exception:
        raise SyncError(
            "无法打开独立浏览器，请关闭其他同步窗口并确认已运行 python -m playwright install chromium。"
        ) from None


def account_tag(data: Path, label):
    """Local consistency check from the public profile label, never login material."""
    if not isinstance(label, str):
        return ""
    match = re.fullmatch(r"\s*抖音号\s*[:：]\s*([A-Za-z0-9._-]{2,64})\s*", label)
    if not match:
        return ""
    return hashlib.sha256((str(data.resolve()) + "\n" + match[1]).encode()).hexdigest()


def _profile(page, data):
    if not _official(page.url, "/user/self") or not hasattr(page, "locator"):
        return ""
    try:
        # Read only a short, visible account label at the head of the profile.
        label = page.evaluate(r"""() => {
            const source = document.body.innerText.slice(0, 800);
            const m = source.match(/(?:^|\s)(抖音号\s*[:：]\s*[\w.-]{2,64})(?=\s|$)/);
            return m?.[1] || '';
        }""")
    except Exception:
        return ""
    return account_tag(data, label)


def fetch(
    data: Path,
    progress: Callable[[int], None] = lambda n: None,
    stop: Callable[[], bool] = lambda: False,
    audio=None,
    context=None,
) -> dict:
    """Return the completed shelf. Optional ephemeral tracks never enter the snapshot."""
    _check_stop(stop)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise SyncError("请先安装可选依赖 playwright 及其 Chromium 浏览器。") from None
    # Do not publish a partial queue if a login or pagination fails.
    staged = (
        indexing.Tracks(getattr(audio, "combined", False))
        if audio is not None
        else None
    )
    try:
        if context is None:
            with sync_playwright() as playwright:
                ctx = open_context(playwright, data)
                try:
                    _check_stop(stop)
                    page = ctx.pages[0] if ctx.pages else ctx.new_page()
                    items = _read(page, progress, stop, staged)
                    identity = _profile(page, data)
                finally:
                    ctx.close()
        else:
            page = context.new_page()
            try:
                items = _read(page, progress, stop, staged)
                identity = _profile(page, data)
            finally:
                if not page.is_closed():
                    page.close()
    except SyncError:
        raise
    except OSError:
        raise SyncError("请检查本地目录的读写权限和浏览器安装。") from None
    except Exception:
        raise SyncError(
            "收藏读取中断，请确认浏览器保持打开并检查网络或登录状态。"
        ) from None
    _check_stop(stop)
    if audio is not None:
        audio.update(staged)
    return {
        "items": items,
        **({"profileTag": identity} if identity else {}),
        "status": "end",
        "at": datetime.now().isoformat(timespec="seconds"),
    }
