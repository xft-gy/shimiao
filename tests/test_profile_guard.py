"""No live profiles, cookies or external calls in these tests."""

import json
import unittest
from unittest.mock import Mock, patch

import browser_session
import catalog
import douyin
import server
import test_auto_plan as plan


class IdentityGuard(unittest.TestCase):
    def setUp(self):
        self.fx = plan.AutoPlanTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.label = "抖音号：example_85"
        self.expected = douyin.account_tag(server.DATA, self.label)

    def read(self, key, tag=""):
        return dict(items=[plan.row(key)], status="end", at="now", profileTag=tag)

    def test_only_visible_self_label_for_library_is_accepted(self):
        self.assertTrue(self.expected)
        self.assertEqual(
            self.expected, douyin.account_tag(server.DATA, " 抖音号 : example_85 ")
        )
        self.assertNotEqual(
            self.expected, douyin.account_tag(server.DATA / "other", self.label)
        )
        self.assertNotIn("example", self.expected)
        for label in (
            None,
            {},
            "",
            "昵称:example_85",
            "抖音号：a@b.com",
            "抖音号：bad#",
        ):
            self.assertEqual(douyin.account_tag(server.DATA, label), "")
        page = Mock(url="https://www.douyin.com/video/12345671")
        self.assertEqual(douyin._profile(page, server.DATA), "")
        page.evaluate.assert_not_called()
        page.url = douyin._HOME
        page.evaluate.return_value = self.label
        self.assertEqual(douyin._profile(page, server.DATA), self.expected)
        page.evaluate.side_effect = TimeoutError
        self.assertEqual(douyin._profile(page, server.DATA), "")

    def test_different_or_missing_label_blocks_all_changes_after_binding(self):
        with patch.object(browser_session, "sync") as fresh:
            fresh.return_value = self.read(plan.A, self.expected)
            server._sync(False)
            server.init()
            before = server.DB.read_bytes()
            for tag in ("", douyin.account_tag(server.DATA, "抖音号:someoneelse")):
                fresh.return_value = self.read(plan.B, tag)
                with self.assertRaisesRegex(douyin.SyncError, "账号"):
                    server._sync(True, recover=True)
                self.assertEqual(server.DB.read_bytes(), before)
                self.assertNotIn(plan.B, server.shelf["items"])
            fresh.return_value = self.read(plan.B, self.expected)
            server._sync(False)
            self.assertEqual(server.shelf["synced"], [plan.B, plan.A])
            for payload in (server.view, catalog.export(server.shelf)):
                text = json.dumps(payload, ensure_ascii=False)
                self.assertNotIn(self.expected, text)
                self.assertNotIn(self.label, text)
                self.assertNotIn("collectionSource", text)

    def test_other_launcher_cannot_start_an_unrelated_browser(self):
        with (
            patch.object(browser_session, "COLLECTION_SOURCE", "primary"),
            patch.object(browser_session, "sync") as read,
        ):
            read.return_value = dict(self.read(plan.A), source="wrong")
            with self.assertRaisesRegex(douyin.SyncError, "来源"):
                server._sync(False)
            read.return_value["source"] = "primary"
            server._sync(False)
        with patch.object(browser_session, "sync") as read:
            with self.assertRaisesRegex(douyin.SyncError, "启动器"):
                server._sync(True)
            read.assert_not_called()
            server._sync(False, local_only=True)
            self.assertEqual(server.shelf["synced"], [plan.A])


class AfterLogin(unittest.TestCase):
    def test_return_to_favorites_just_once_on_authenticated_profile(self):
        import test_douyin as fixtures

        page = fixtures.FakePage(
            *([None] * 40 + [fixtures.request(fixtures.batch([fixtures.row()]))])
        )
        visits = []

        def visit(url, **kw):
            visits.append(url)
            page.url = "https://www.douyin.com/user/self?showTab=post"

        page.goto = visit
        page.locator = Mock()
        page.evaluate = Mock(return_value=True)
        with patch.object(douyin.time, "monotonic", lambda: page.seconds):
            items = douyin._read(page, lambda _: None, lambda: False)
        self.assertEqual(len(items), 1)
        self.assertEqual(visits, [douyin._HOME] * 2)

    def test_no_redirect_when_already_there_unverified_or_elsewhere(self):
        for url in (
            douyin._HOME,
            "https://www.douyin.com/login",
            "https://other.invalid/user/self",
        ):
            page = Mock(url=url)
            page.evaluate.return_value = True
            self.assertFalse(douyin._back_to_favorites(page))
            page.evaluate.assert_not_called()
        page.url = "https://www.douyin.com/user/self"
        page.evaluate.return_value = False
        self.assertFalse(douyin._back_to_favorites(page))
