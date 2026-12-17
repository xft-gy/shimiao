"""专用浏览器线程的离线测试。"""

import os
import sys
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import browser_session as session
import douyin


class BrowserSessionTests(unittest.TestCase):
    def setUp(self):
        session.shutdown()
        self.addCleanup(session.shutdown)

    def test_sync_and_seek_share_one_thread(self):
        calls = []
        context = Mock()
        page = Mock()
        page.is_closed.return_value = False
        context.pages = [page]

        def open_browser(pw, data):
            calls.append(threading.get_ident())
            return context

        def fetch(data, progress, stop, audio, context):
            calls.append(threading.get_ident())
            progress(1)
            return dict(context=context, audio=audio, stopped=stop())

        def seek(page, key, start, end, stop):
            calls.append(threading.get_ident())
            return dict(ok=True, actual=start, message="已定位")

        fake = SimpleNamespace(sync_playwright=nullcontext)
        with (
            patch.dict(sys.modules, {"playwright.sync_api": fake}),
            patch.object(douyin, "open_context", open_browser, create=True),
            patch.object(douyin, "fetch", fetch),
            patch.object(session.player, "seek", seek),
        ):
            db = Path("test")
            progress = Mock()
            initial = session.sync(db, progress, lambda: False, audio="test")
            self.assertEqual(initial, dict(context=None, audio="test", stopped=False))
            self.assertTrue(session.seek(db, "1000000001", 2)["ok"])
            second = session.sync(db, progress, lambda: True)
            self.assertIs(second["context"], context)
            self.assertTrue(second["stopped"])
            self.assertEqual(session.seek(db, "1000000001", 8, 10)["actual"], 8)
            context.close.assert_not_called()
            self.assertEqual(len(calls), 5)
            self.assertEqual(len(set(calls)), 1)
            self.assertNotEqual(calls[0], threading.get_ident())
            session.shutdown()
            session.shutdown()
            context.close.assert_called_once()

    def test_failure_and_shutdown(self):
        entered = threading.Event()

        def fetch(data, progress, stop, **kw):
            entered.set()
            for _ in range(200):
                if stop():
                    return "stopped"
                threading.Event().wait(0.01)
            return "timeout"

        with patch.object(douyin, "fetch", side_effect=douyin.SyncError("中断")):
            with self.assertRaisesRegex(douyin.SyncError, "中断"):
                session.sync(Path("test"), None, lambda: False)
        result = []
        with patch.object(douyin, "fetch", fetch):
            t = threading.Thread(
                target=lambda: result.append(
                    session.sync(Path("test"), None, lambda: False)
                )
            )
            t.start()
            self.assertTrue(entered.wait(timeout=2))
            session.shutdown()
            t.join(2)
        self.assertEqual(result, ["stopped"])

    @unittest.skipUnless(os.environ.get("SHIMIAO_TEST_BROWSER"), "未设置测试浏览器")
    def test_persistent_browser_and_reopen(self):
        contexts = []

        def open_browser(pw, data):
            ctx = pw.chromium.launch_persistent_context(
                str(data),
                executable_path=os.environ["SHIMIAO_TEST_BROWSER"],
                headless=True,
                offline=True,
            )
            contexts.append(ctx)
            return ctx

        def play(page, key, start, end, stop):
            if start == 1:
                # 同步后，临时页已消失，播放页仍是先前的页面。
                self.assertEqual(len(page.context.pages), 1)
                self.assertEqual(page.locator("b").inner_text(), "offline")
                page.close()
            else:
                page.set_content("<b>offline</b>")
            return dict(ok=True, actual=start, message="已定位")

        def read(page, progress, stop, audio):
            page.set_content("<b>collection</b>")
            return [dict(count=len(page.context.pages))]

        with (
            TemporaryDirectory() as root,
            patch.object(douyin, "open_context", open_browser, create=True),
            patch.object(douyin, "_read", read),
            patch.object(session.player, "seek", play),
        ):
            data = Path(root)
            self.assertEqual(
                session.sync(data, None, lambda: False)["items"], [dict(count=1)]
            )
            self.assertTrue(session.seek(data, "1000000001", 0)["ok"])
            self.assertEqual(
                session.sync(data, None, lambda: False)["items"], [dict(count=2)]
            )
            self.assertTrue(session.seek(data, "1000000001", 1)["ok"])
            self.assertEqual(len(contexts), 2)
            self.assertTrue(session.seek(data, "1000000001", 2)["ok"])
            self.assertEqual(len(contexts), 3)
            session.shutdown()
