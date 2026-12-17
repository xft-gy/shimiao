"""离线校验。可选设 SHIMIAO_TEST_BROWSER 为 Chrome 路径来运行真实播放器测试。"""

import base64
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import player


KEY = "1000000000000000001"
URL = "https://www.douyin.com/video/" + KEY


def fixture_page():
    page = Mock(url=URL)
    page.is_closed.return_value = False
    page.goto.return_value = SimpleNamespace(status=200)
    return page


class PlayerTests(unittest.TestCase):
    def test_invalid_request_never_navigates(self):
        page = fixture_page()
        for params in (
            (KEY + "?redirect", 8),
            ("abc", 8),
            (KEY, True),
            (KEY, "8"),
            (KEY, -1),
            (KEY, float("nan")),
            (KEY, 0, float("inf")),
            (KEY, 4, 4),
        ):
            self.assertFalse(player.seek(page, *params)["ok"])
        self.assertFalse(player.seek(page, KEY, 8, stop=lambda: True)["ok"])
        page.goto.assert_not_called()

    def test_redirect_and_error(self):
        for url in (URL + "0", URL.replace(".com", ".com.invalid"), "http:" + URL[6:]):
            page = fixture_page()
            page.url = url
            self.assertFalse(player.seek(page, KEY, 0)["ok"])
            page.evaluate.assert_not_called()
        page = fixture_page()
        page.goto.return_value.status = 403
        self.assertFalse(player.seek(page, KEY, 0)["ok"])
        page.evaluate.assert_not_called()
        page.goto.side_effect = RuntimeError("private")
        self.assertNotIn("private", player.seek(page, KEY, 0)["message"])

    def test_check_position(self):
        page = fixture_page()
        retry = dict(ok=False, retry=True, message="等待播放器")
        ok = dict(ok=True, actual=8.02, message="已找到")
        page.evaluate.side_effect = [retry, ok, dict(ok=True, actual=4)]
        self.assertEqual(player.seek(page, KEY, 8, 16), ok)
        self.assertEqual(page.goto.call_args.args[0], URL)
        self.assertEqual(page.evaluate.call_args.args[1], dict(id=KEY, start=8, end=16))
        self.assertEqual(page.wait_for_timeout.call_count, 1)
        self.assertFalse(player.seek(page, KEY, 8)["ok"])


@unittest.skipUnless(os.environ.get("SHIMIAO_TEST_BROWSER"), "未设置测试浏览器")
class PlaybackTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        self.addCleanup(pw.stop)
        browser = pw.chromium.launch(executable_path=os.environ["SHIMIAO_TEST_BROWSER"])
        self.addCleanup(browser.close)
        self.page = browser.new_page(service_workers="block", offline=True)
        self.html = ""
        self.page.route("**/*", self.route)

    def route(self, route):
        if route.request.url == URL:
            route.fulfill(content_type="text/html; charset=utf-8", body=self.html)
        else:
            route.abort()

    def test_seek_and_pause(self):
        clip = (Path(__file__).resolve().parents[1] / "demo/clip.mp4").read_bytes()
        src = base64.b64encode(clip).decode()
        self.html = f"""
          <video style="width:960px;height:540px;display:none"></video>
          <video width="280" height="180" data-aweme-id="1000000000000000002"></video>
          <video id="main" width="480" height="270" data-aweme-id="{KEY}"
            preload="auto" src="data:video/mp4;base64,{src}"></video>"""
        result = player.seek(self.page, KEY, 8, 8.9)
        self.assertTrue(result["ok"], result)
        self.assertAlmostEqual(result["actual"], 8, delta=0.1)
        self.page.wait_for_function(
            "main.paused && main.currentTime >= 8.9", timeout=3500
        )
        self.assertTrue(self.page.evaluate("main.muted && main.currentTime < 9.5"))
        self.assertFalse(player.seek(self.page, KEY, 30)["ok"])

    def test_modal_and_page_change(self):
        self.html = (
            '<div role="dialog">扫码登录</div><video width="640" height="360"></video>'
        )
        self.assertIn("登录", player.seek(self.page, KEY, 0)["message"])
        self.page.evaluate(
            "history.replaceState(null,'','?modal_id=1000000000000000002')"
        )
        result = self.page.evaluate(player.SEEK_JS, dict(id=KEY, start=0))
        self.assertFalse(result["ok"])
        self.assertIn("离开", result["message"])
