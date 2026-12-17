"""在用户打开的抖音作品页控制原生播放器。没有媒体下载或地址解析。"""

from __future__ import annotations

import math
import re
import time
from urllib.parse import urlsplit

# 只静音目标作品页的初次播放，不改浏览器或设备音量，用户随后可自行开声。
_MUTE = r"""(() => {
  if (!['https://www.douyin.com','https://douyin.com'].includes(location.origin)
      || !/^\/video\/\d{8,22}\/?$/.test(location.pathname)) return;
  const seen = new WeakSet();
  function mute(e) {
    if (e.target instanceof HTMLVideoElement && !seen.has(e.target)) {
      e.target.muted = true;
      seen.add(e.target);
    }
  }
  document.addEventListener('play', mute, true);
  document.addEventListener('loadedmetadata', mute, true);
})()"""

# 可单独传给 page.evaluate。只读页面地址、可见节点和 HTMLMediaElement 的播放状态。
SEEK_JS = r"""async ({id, start, end}) => {
  const fail = (message, retry = false) => ({ok:false, actual:null, message, retry});
  const rightPage = () =>
    ['https://www.douyin.com','https://douyin.com'].includes(location.origin) &&
    location.pathname.replace(/\/$/, '') === '/video/' + id &&
    new URL(location.href).searchParams.getAll('modal_id').every(x => x === id);
  if (!rightPage()) return fail('已离开对应作品页，请重新打开原视频。');
  const area = node => {
    const r = node.getBoundingClientRect();
    if (node.checkVisibility && !node.checkVisibility({opacityProperty:true,visibilityProperty:true})) return 0;
    const css = getComputedStyle(node);
    if (css.visibility !== 'visible' || Number(css.opacity) === 0) return 0;
    return Math.max(0, Math.min(innerWidth,r.right) - Math.max(0,r.left)) *
           Math.max(0, Math.min(innerHeight,r.bottom) - Math.max(0,r.top));
  };
  const blocked = () => [...document.querySelectorAll(
    '[role="dialog"],[id*="captcha"],[class*="captcha"],iframe[src*="captcha"],[class*="login-mask"]'
  )].some(n => area(n) > 0 &&
    (/captcha|login-mask/i.test(n.id+' '+n.className+' '+(n.src || '')) ||
     /扫码登录|登录后|验证码|安全验证|请完成验证/.test(n.innerText)));
  const login = '请在抖音官网完成登录或验证后，再点一次原视频定位。';
  if (blocked()) return fail(login);
  // 优先采用可确认作品编号的播放器。没有编号时，只接受明显占主导的可见视频。
  const choose = () => {
    const candidates = [];
    for (const v of document.querySelectorAll('video')) {
      const size = area(v);
      if (size < 12000) continue;
      const box = v.closest('[data-aweme-id],[data-video-id],[data-item-id],a[href*="/video/"]');
      const vid = box && (box.dataset.awemeId || box.dataset.videoId || box.dataset.itemId ||
        (box.getAttribute('href') || '').match(/\/video\/(\d+)/)?.[1]);
      const known = /^\d{8,22}$/.test(vid);
      if (known && vid !== id) continue;
      if (!known && v.closest('aside, [data-e2e*="recommend-list"]')) continue;
      candidates.push({v, size, match:known});
    }
    candidates.sort((a,b) => b.match - a.match || b.size - a.size);
    const [a,b] = candidates;
    if (!a || (b && a.match === b.match && b.size > a.size * 0.75)) return null;
    return a.v;
  };
  const v = choose();
  if (!v) {
    const body = document.body?.innerText || '';
    if (/作品已删除|作品不存在|暂时无法观看|视频不见了|作品暂不可见/.test(body))
      return fail('原作品已删除或暂不可见，请检查抖音的访问权限。');
    if (/登录后观看|登录后即可|安全验证|请完成验证/.test(body)) return fail(login);
    return fail('未能确认原视频播放器，请检查抖音页面并按提示时间手动定位。',true);
  }
  if (v.error) return fail('原视频加载失败，请检查网络或在抖音中重试。');
  if (v.readyState < 1 || !Number.isFinite(v.duration) || v.duration <= 0)
    return fail('视频尚未加载完成，请稍后再试。',true);
  if (start >= v.duration) return fail('时间超过原片长度，请核对字幕和作品。');
  const pending = '播放器还没有到达指定时间，请按提示时间手动定位。';
  const wait = ms => new Promise(r => setTimeout(r,ms));
  try {
    v.muted = true;
    v.pause();
    if (Math.abs(v.currentTime-start) > 0.03) v.currentTime = start;
    // 只设置 currentTime 不等于定位成功。等待解码，防止首页恢复进度覆盖起点。
    const deadline = performance.now()+1500;
    while (v.seeking || v.readyState < 2) {
      if (performance.now() >= deadline) return fail(pending,true);
      await wait(75);
    }
    await wait(260);
    if (!rightPage() || blocked()) return fail('作品页已变化，请检查登录和当前作品。');
    if (!v.isConnected || choose() !== v || v.seeking || v.readyState < 2 ||
        Math.abs(v.currentTime-start) > 0.45) return fail(pending,true);
    const actual = v.currentTime;
    if (end > start && end < v.duration) {
      // 仅控制本次片段。用户拖动进度条或页面换片即交还控制。
      const release = () => {
        v.removeEventListener('timeupdate', check);
        v.removeEventListener('seeking', release);
        v.removeEventListener('emptied', release);
      };
      const check = () => {
        if (!rightPage() || !v.isConnected) return release();
        if (v.currentTime >= end) {release();v.pause();}
      };
      v.addEventListener('timeupdate', check);
      v.addEventListener('seeking', release);
      v.addEventListener('emptied', release);
    }
    v.play().catch(() => {});
    return {ok:true, actual, message:'已定位到原视频。初始静音，可在播放器中点播放或开声音。'};
  } catch (_) {
    return fail('播放器暂时不能定位，请在抖音中按提示时间手动定位。',true);
  }
}"""


def _error(message):
    return dict(ok=False, message=message, actual=None)


def _valid_time(t):
    return type(t) in (int, float) and 0 <= t <= 1e8 and math.isfinite(t)


def seek(
    page, work_id: str, start: float, end: float | None = None, stop=lambda: False
):
    """在调用方的独立 Playwright 页面定位。调用方保留页面，供用户继续观看。"""
    if not isinstance(work_id, str) or not re.fullmatch(r"[0-9]{8,22}", work_id):
        return _error("作品编号无效。")
    if not _valid_time(start) or (
        end is not None and (not _valid_time(end) or end <= start)
    ):
        return _error("片段时间无效。")
    path = "/video/" + work_id
    canceled = "已取消原视频定位。"
    fallback = "无法确认播放位置，请在抖音上手动定位。"
    try:
        if stop():
            return _error(canceled)
        deadline = time.monotonic() + 10
        if not getattr(page, "_shimiao_mute", False):
            page.add_init_script(_MUTE)
            page._shimiao_mute = True
        page.bring_to_front()
        response = page.goto(
            "https://www.douyin.com" + path, wait_until="commit", timeout=8500
        )
        if response and response.status >= 400:
            return _error("作品页暂不可用，请检查登录或访问权限，稍后再试。")
        args = dict(id=work_id, start=start, end=end)
        while time.monotonic() < deadline:
            if stop() or page.is_closed():
                return _error(canceled)
            url = urlsplit(page.url)
            if (
                url.scheme != "https"
                or url.netloc not in ("www.douyin.com", "douyin.com")
                or url.path.rstrip("/") != path
            ):
                return _error("未打开对应作品，请先在抖音官网完成登录或验证。")
            try:
                result = page.evaluate(SEEK_JS, args)
            except Exception as exc:
                if "Execution context was destroyed" not in str(exc):
                    raise
            else:
                if stop():
                    return _error(canceled)
                if result.get("ok"):
                    actual = result.get("actual")
                    if not _valid_time(actual) or abs(actual - start) > 0.45:
                        return _error(fallback)
                    return dict(ok=True, message=result["message"], actual=actual)
                fallback = result["message"]
                if not result.get("retry"):
                    break
            page.wait_for_timeout(300)
        return _error(fallback)
    except Exception:
        return _error("原视频窗口关闭或加载异常，请检查网络及登录状态后重试。")
