"""Recheck a previously eligible item using its normal, visible work page.

Only the current page may supply a fresh grant. No URL cache, page audio
capture, separate API request, or fallback to a combined movie.
"""

from __future__ import annotations

from collections import deque
from urllib.parse import urlsplit

import audio_index
import catalog
import douyin
import player


def _detail(url):
    parts = urlsplit(url)
    return (
        parts.scheme == "https"
        and parts.netloc in ("www.douyin.com", "douyin.com", "www-hj.douyin.com")
        and parts.path.rstrip("/") == "/aweme/v1/web/aweme/detail"
    )


def lookup(page, key, duration, stop):
    """Return (track, status) for exactly one previously listed video."""
    catalog.check(isinstance(key, str) and catalog.DIGITS.fullmatch(key))
    if not 0 < duration <= audio_index.MAX_SECONDS:
        return None, "时长未知或超过 60 分钟"
    requests = deque()

    def observe(request):
        if _detail(request.url) and len(requests) < 25:
            requests.append(request)

    path = "/video/" + key
    page.on("requestfinished", observe)
    try:
        douyin._check_stop(stop)
        # Reuse playback validation, including login/verification prompts.
        result = player.seek(page, key, 0, 0.5, stop)
        douyin._check_stop(stop)
        if not result.get("ok"):
            raise douyin.SyncError("原作品暂时无法确认或需要登录验证，已暂停补查。")
        if not requests:
            page.wait_for_timeout(750)
        douyin._check_stop(stop)
        if not douyin._official(page.url, path):
            raise douyin.SyncError("已离开原作品页，补查已暂停。")
        if len(requests) > 24:
            raise douyin.SyncError("作品页返回太多详情，补查已暂停。")
        selected = None
        responses = [r.response() for r in list(requests)]
        if any(r and r.status in (401, 403, 429) for r in responses):
            raise audio_index.Pause
        for response in responses:
            if not response or response.status != 200:
                continue
            try:
                data = response.json()
            except ValueError:
                continue
            if not isinstance(data, dict) or type(data.get("status_code")) is not int:
                continue
            if data["status_code"] != 0:
                continue
            raw = data.get("aweme_detail")
            if not isinstance(raw, dict) or str(raw.get("aweme_id")) != key:
                continue
            item = douyin._item(raw)
            if item["kind"] != "video" or abs(item["duration"] - duration) > 1:
                return None, "作品类型或时长变化，跳过音轨"
            track, reason = audio_index.select(raw, item["duration"], combined=False)
            if not track or track.combined:
                return None, reason or "没有可用的独立音轨"
            selected = track
        douyin._check_stop(stop)
        if not douyin._official(page.url, path):
            raise douyin.SyncError("原作品页已变化，补查已暂停。")
        if selected:
            return selected, ""
        return None, "未能核对原作品的音轨许可"
    finally:
        page.remove_listener("requestfinished", observe)
        requests.clear()
