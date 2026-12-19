"""合成数据测试，不启动真实浏览器，也不访问网络。"""

import json
import os
import sys
import unittest
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import douyin


def row(i=1, **fields):
    return {"aweme_id": str(10000000 + i), **fields}


def batch(rows, more=0, cursor=10):
    return {"status_code": 0, "aweme_list": rows, "has_more": more, "cursor": cursor}


def request(body, cursor=0, status=200, host="www.douyin.com", failure=None):
    url = f"https://{host}/aweme/v1/web/aweme/listcollection/?cursor={cursor}"
    response = SimpleNamespace(status=status, json=lambda: body)
    return SimpleNamespace(url=url, response=lambda: response, failure=failure)


class FakePage:
    def __init__(self, *requests):
        self.requests = iter(requests)
        self.handlers = {}
        self.seconds = 0
        self.scrolls = []
        self.closed = False

    def on(self, name, handler):
        self.handlers[name] = handler

    def goto(self, url, **kwargs):
        self.url = url

    def is_closed(self):
        return self.closed

    def wait_for_timeout(self, milliseconds):
        self.seconds += milliseconds / 1000
        req = next(self.requests, None)
        if req:
            self.handlers["requestfailed" if req.failure else "requestfinished"](req)

    def evaluate(self, script):
        self.scrolls.append(self.seconds)


class CollectionTests(unittest.TestCase):
    def test_only_allowed_fields_leave_parser(self):
        raw = row(
            desc="  标题\x00\u202e\ud800\n后半段  ",
            author={"nickname": "作者", "uid": "private"},
            video={"duration": "12500", "play_addr": "private"},
            extra="private",
        )
        self.assertEqual(
            douyin._item(raw),
            {
                "id": "10000001",
                "title": "标题 后半段",
                "author": "作者",
                "kind": "video",
                "duration": 12.5,
            },
        )
        raw = row(
            desc={"token": "private"},
            author={"nickname": ["private"]},
            item_title="后备标题",
            video=["private"],
            duration="NaN",
        )
        result = douyin._item(raw)
        self.assertNotIn("private", json.dumps(result, allow_nan=False))
        self.assertEqual(
            (result["title"], result["author"], result["duration"]), ("后备标题", "", 0)
        )

    def test_types_and_bounds(self):
        self.assertEqual(
            douyin._item(row(article_info={"a": 1}, images=[1]))["kind"], "article"
        )
        self.assertEqual(douyin._item(row(aweme_type=68))["kind"], "image")
        result = douyin._item(
            row(desc="字" * 1900, author={"nickname": "名" * 125}, duration=-8000)
        )
        self.assertEqual(
            (len(result["title"]), len(result["author"]), result["duration"]),
            (1800, 110, 0),
        )

    def test_empty_or_malformed_first_page(self):
        for body in (
            None,
            [],
            {},
            batch(None),
            batch([]),
            batch([], 1),
            batch(None, 1),
            batch([row()], "false"),
            batch([row()], True, None),
            batch([row(), {"aweme_id": "1234567x"}]),
            batch([row(), None]),
            dict(batch([row()]), status_code=False),
        ):
            with self.subTest(body=body), self.assertRaises(douyin.SyncError):
                douyin._Collection().add(body, "0")

    def test_duplicate_cannot_undo_restriction_or_ignore_captions(self):
        track = object()
        for first, second in ((True, False), (False, True), (True, True)):
            audio = {}
            c = douyin._Collection(audio)
            with patch("audio_index.select") as select:
                select.return_value = (track, "") if first else (None, "restricted")
                c.add(batch([row()], 1), "0")
                select.return_value = (track, "") if second else (None, "restricted")
                c.add(batch([row(), row(2)], 1, 20), "10")
                self.assertEqual("10000001" in audio, first and second)
                sub = {
                    "subtitle_vtt": "WEBVTT\n\n00:00:00.000 --> 00:00:02.000\n测试\n"
                }
                c.add(batch([row(video=sub), row(3)]), "20")
                self.assertNotIn("10000001", audio)
                self.assertEqual(c.items["10000001"]["times"][0]["text"], "测试")
                self.assertNotIn("indexStatus", c.items["10000001"])

    def test_final_null_list_only_after_items(self):
        for terminal in (None, []):
            c = douyin._Collection()
            self.assertFalse(c.add(batch([row()], 1), "0"))
            self.assertTrue(c.add(batch(terminal, 0), "10"))
            self.assertEqual(len(c.items), 1)

    def test_bad_second_page(self):
        for body, cursor in (
            (batch([row(2)], 1, 10), "10"),
            (batch([row(2)]), "20"),
            (batch([row()]), "10"),
            (batch(None, 1), "10"),
            ({"status_code": 0, "has_more": 0}, "10"),
            (dict(batch([row(2)]), status_code=1), "10"),
        ):
            c = douyin._Collection()
            c.add(batch([row()], True), "0")
            with (
                self.subTest(body=body, cursor=cursor),
                self.assertRaises(douyin.SyncError),
            ):
                c.add(body, cursor)

    def test_limit_discards_overflow(self):
        with patch.object(douyin, "_LIMIT", 1), self.assertRaises(douyin.SyncError):
            douyin._Collection().add(batch([row(), row(2)]), "0")

    def test_ambiguous_pagination(self):
        for suffix in ("", "?cursor=", "?cursor=10&cursor=20"):
            c = douyin._Collection()
            c.add(batch([row()], 1), "0")
            second = request(batch([row(2)]), 10)
            second.url = second.url.split("?")[0] + suffix
            with self.subTest(suffix=suffix), self.assertRaises(douyin.SyncError):
                douyin._consume(c, second)


class BrowserTests(unittest.TestCase):
    def run_fake(self, page, stop=lambda: False):
        self.counts = []
        context = SimpleNamespace(pages=[page], close=Mock())
        launch = Mock(return_value=context)
        playwright = SimpleNamespace(
            chromium=SimpleNamespace(launch_persistent_context=launch)
        )
        api = SimpleNamespace(sync_playwright=lambda: nullcontext(playwright))
        with (
            TemporaryDirectory() as folder,
            patch.dict(os.environ, {"SHIMIAO_USE_CHROME": ""}),
            patch.dict(sys.modules, {"playwright.sync_api": api}),
            patch.object(douyin.time, "monotonic", lambda: page.seconds),
        ):
            data = Path(folder)
            try:
                return douyin.fetch(data, self.counts.append, stop)
            finally:
                launch.assert_called_once_with(
                    user_data_dir=str((data / "douyin-profile").resolve()),
                    headless=False,
                    accept_downloads=False,
                )
                context.close.assert_called_once()
                self.assertEqual(list(data.iterdir()), [data / "douyin-profile"])

    def test_collection_on_alternate_host_does_not_expand_navigation(self):
        host = "www-hj.douyin.com"
        path = douyin._COLLECTION_PATH
        page = FakePage(
            request(batch([row(7)]), host=host + ".invalid"),
            request(batch([row(8)]), host="other.douyin.com"),
            request(batch([row(1)], 1), host=host),
            request(batch([row(2)]), cursor=10),
        )
        result = self.run_fake(page)
        self.assertEqual([r["id"] for r in result["items"]], ["10000001", "10000002"])
        self.assertFalse(
            douyin._official("https://" + host + "/user/self", "/user/self")
        )
        for url in (
            "http://" + host + path,
            "https://" + host + ":8181" + path,
            "https://" + host + path + "_old",
            "https://www.douyin.com@" + host + path,
        ):
            self.assertFalse(douyin._official(url, path))

    def test_login_deduplication_and_explicit_end(self):
        page = FakePage(
            request(batch([row(9)]), host="www.douyin.com.invalid"),
            request({}, status=401),
            request({"status_code": 1}),
            request(batch([row()], "1")),
            *([None] * 11),
            request(batch([row(), row(2)], 1, 20), 10),
            request(batch(None, 0), 20),
        )
        result = self.run_fake(page)
        self.assertEqual(result["status"], "end")
        datetime.fromisoformat(result["at"])
        self.assertEqual(
            [item["id"] for item in result["items"]], ["10000001", "10000002"]
        )
        self.assertEqual(self.counts, [1, 2])
        self.assertEqual(page.scrolls, [3.5])

    def test_errors_never_return_partial_data(self):
        for req in (
            request({}, status=429),
            request({}, status=500),
            request({}, failure="private"),
            request(batch([row()]), 0),
        ):
            page = FakePage(request(batch([row()], 1)), req)
            with self.subTest(req=req), self.assertRaises(douyin.SyncError) as info:
                self.run_fake(page)
            self.assertNotIn("private", str(info.exception))
            self.assertEqual(self.counts, [1])

    def test_timeout_and_scroll_rate(self):
        page = FakePage(request(batch([row()], 1)))
        with self.assertRaisesRegex(douyin.SyncError, "超时"):
            self.run_fake(page)
        self.assertEqual(page.scrolls, [2.75, 10.75, 18.75, 26.75])
        with self.assertRaisesRegex(douyin.SyncError, "登录"):
            self.run_fake(FakePage())

    def test_cancel_even_on_last_page(self):
        page = FakePage(request(batch([row()])))
        with self.assertRaisesRegex(douyin.SyncError, "取消"):
            self.run_fake(page, lambda: bool(self.counts))

    def test_dependency_optional(self):
        with (
            patch.dict(sys.modules, {"playwright.sync_api": None}),
            TemporaryDirectory() as folder,
        ):
            with self.assertRaisesRegex(douyin.SyncError, "playwright"):
                douyin.fetch(Path(folder))
            self.assertFalse(list(Path(folder).iterdir()))


if __name__ == "__main__":
    unittest.main()
