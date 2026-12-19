"""Offline browser checks for the sync review and first-run settings."""

import os
import unittest
from pathlib import Path

import indexing

ROOT = Path(__file__).resolve().parents[1]
BASE = "https://shimiao.invalid/"
A, B, C, D = ("10000001", "10000002", "10000003", "10000004")


@unittest.skipUnless(os.environ.get("SHIMIAO_TEST_BROWSER"), "未设置测试浏览器")
class SyncUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        cls.addClassCleanup(pw.stop)
        cls.browser = pw.chromium.launch(
            executable_path=os.environ["SHIMIAO_TEST_BROWSER"]
        )
        cls.addClassCleanup(cls.browser.close)

    def setUp(self):
        self.page = self.browser.new_page(service_workers="block", offline=True)
        self.addCleanup(self.page.close)
        self.errors = []
        self.page.on("pageerror", lambda error: self.errors.append(str(error)))
        self.page.set_default_timeout(3500)
        self.page.route("**/*", self.route)
        self.sent = []
        self.shelf = dict(at="2026-01-01T10:00:00", synced=[A, B, C])
        indexing.record_sync(self.shelf, [A, D], "2026-01-02T09:00:00")
        self.auto = dict(enabled=False, speech=False, combined=False, budgetMB=1000)
        self.onboard = False
        self.missing = []
        self.sync = True
        self.asr = True
        self.demo = False
        self.busy = False
        self.stale = False
        self.rev = 1

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def route(self, route):
        url = route.request.url
        if not url.startswith(BASE):
            self.errors.append("外部请求")
            return route.abort()
        path = url[len(BASE) :] or "index.html"
        if path in ("index.html", "app.js", "style.css", "search.js"):
            return route.fulfill(path=ROOT / path)
        job = dict(rev=self.rev, busy=self.busy, label="", error=False)
        if path == "api/job":
            return route.fulfill(json=job)
        if path == "api/list":
            items = []
            if self.demo:
                items.append(
                    dict(
                        id=A,
                        title="虚构演示",
                        kind="video",
                        demo=True,
                        times=[dict(start=1, end=2, text="批量改字幕")],
                    )
                )
            if self.shelf["synced"]:
                for key in [A, B, C, D]:
                    items.append(
                        dict(
                            id=key,
                            title="本机示例 " + key,
                            kind="video",
                            live=key in self.shelf["synced"],
                            syncMissing=key in self.shelf["syncSnapshot"]["missing"],
                        )
                    )
            return route.fulfill(
                json=dict(
                    items=items,
                    auto=self.auto,
                    job=job,
                    state=dict(by={C: dict(archive=True)}, folders=[]),
                    at=self.shelf["at"],
                    syncReview=indexing.sync_review(self.shelf),
                    features=dict(
                        sync=self.sync,
                        asr=self.asr,
                        onboard=self.onboard,
                        setupMissing=self.missing,
                    ),
                )
            )
        if path == "api/update":
            request = route.request.post_data_json
            self.sent.append(request)
            self.rev += 1
            if request["action"] == "configure":
                self.auto.update(request)
            elif request["action"] == "demo":
                self.demo = True
            elif self.stale:
                indexing.record_sync(self.shelf, [A, B, D], "2026-01-02T11:00:00")
                return route.fulfill(status=400, json={"error": "清单已变化"})
            else:
                self.shelf = indexing.review_change(
                    self.shelf,
                    request["token"],
                    accept=request["action"] == "accept_sync",
                )
            return route.fulfill(json={"ok": True})
        self.errors.append("unexpected " + path)
        route.abort()

    def open(self):
        self.page.goto(BASE)
        self.page.locator("#loading").wait_for(state="hidden")

    def test_review_and_restore_including_archived(self):
        from playwright.sync_api import expect

        self.open()
        page = self.page
        expect(page.locator("#reviewCounts")).to_contain_text("较基线新增 1 条")
        for width in [320, 390, 950, 1280]:
            page.set_viewport_size(dict(width=width, height=800))
            self.assertTrue(page.evaluate("document.body.scrollWidth<=innerWidth"))
        page.click("#showMissing")
        expect(page.locator(".item")).to_have_count(2)
        expect(page.locator(".item").last).to_contain_text("已归档")
        page.click("#showMissing")
        expect(page.locator(".item")).to_have_count(3)
        initial = self.shelf["syncSnapshot"]["token"]
        page.click("#acceptSync")
        expect(page.locator("#restoreSync")).to_be_visible()
        expect(page.locator(".item")).to_have_count(2)
        page.click("#restoreSync")
        expect(page.locator("#acceptSync")).to_be_visible()
        expect(page.locator(".item")).to_have_count(3)
        self.assertEqual(self.sent[0], dict(action="accept_sync", token=initial))
        self.assertEqual(self.sent[1]["action"], "restore_sync")
        self.assertNotEqual(self.sent[1]["token"], initial)

    def test_busy_then_stale_does_not_resubmit(self):
        from playwright.sync_api import expect

        self.busy = True
        self.open()
        expect(self.page.locator("#acceptSync")).to_be_disabled()
        self.busy = False
        self.stale = True
        self.page.reload()
        self.page.click("#acceptSync")
        expect(self.page.locator("#toast")).to_contain_text("清单已变化")
        expect(self.page.locator("#reviewTitle")).to_contain_text("读到 3 条")
        self.assertEqual(len(self.sent), 1)

    def test_complete_sync_clears_missing_view_without_user_action(self):
        from playwright.sync_api import expect

        self.open()
        page = self.page
        page.click("#showMissing")
        indexing.record_sync(self.shelf, [A, B, C, D], "2026-01-03T10:00:00")
        self.rev += 1
        page.evaluate("poll()")
        expect(page.locator("#syncReview")).to_be_hidden()
        expect(page.locator('[data-view="missing"]')).to_have_count(0)
        expect(page.locator("#heading")).to_have_text("抖音同步")
        self.assertFalse(self.sent)

    def test_first_run_no_implicit_audio_and_manual_plan_shortcut(self):
        from playwright.sync_api import expect

        self.shelf = dict(synced=[], at="")
        self.open()
        page = self.page
        expect(page.locator("#syncReview")).to_be_hidden()
        page.click("#startAuto")
        expect(page.locator("#autoEnabled")).to_be_checked()
        expect(page.locator("#autoSpeech")).not_to_be_checked()
        page.click("#xpop")
        page.click("#startOnce")
        page.check("#syncAudio")
        page.check("#syncCombined")
        page.click("#syncToAuto")
        self.assertFalse(self.sent)
        expect(page.locator("#autoSpeech")).not_to_be_checked()
        page.check("#autoSpeech")
        expect(page.locator("#autoCombined")).not_to_be_checked()
        expect(page.locator("#autoRecover")).not_to_be_checked()
        page.click("#mediaSummary")
        page.fill("#budgetMB", "240")
        page.click("#apply")
        expect(page.locator("#autoFlag")).to_be_visible()
        self.assertEqual(
            self.sent,
            [
                dict(
                    action="configure",
                    enabled=True,
                    speech=True,
                    combined=False,
                    recover=False,
                    budgetMB=240,
                )
            ],
        )

    def test_onboarding_requires_consent_and_dismissal_survives_refresh(self):
        from playwright.sync_api import expect

        self.onboard = True
        self.shelf = dict(synced=[], at="")
        self.open()
        page = self.page
        expect(page.locator("#autoPlan .setupHint")).to_contain_text("授权")
        expect(page.locator("#autoEnabled")).to_be_checked()
        expect(page.locator("#autoSpeech")).to_be_checked()
        expect(page.locator("#autoRecover")).to_be_checked()
        expect(page.locator("#autoCombined")).not_to_be_checked()
        expect(page.locator("#onlineMedia")).to_contain_text("网页加载另计流量")
        self.assertFalse(self.sent)
        page.click("#skipAuto")
        self.rev += 1
        page.evaluate("poll()")
        expect(page.locator("#form")).to_be_hidden()
        page.reload()
        page.locator("#loading").wait_for(state="hidden")
        expect(page.locator("#form")).to_be_hidden()
        self.assertFalse(self.sent)

    def test_onboarding_does_not_interrupt_busy_session_or_existing_plan(self):
        from playwright.sync_api import expect

        self.onboard = self.busy = True
        self.open()
        expect(self.page.locator("#form")).to_be_hidden()
        self.busy = False
        self.rev += 1
        self.page.evaluate("poll()")
        expect(self.page.locator("#form")).to_be_hidden()
        self.auto["enabled"] = True
        self.page.reload()
        expect(self.page.locator("#autoFlag")).to_be_visible()
        expect(self.page.locator("#form")).to_be_hidden()
        self.assertFalse(self.sent)

    def test_onboarding_one_click_and_speech_off_clears_recovery(self):
        from playwright.sync_api import expect

        self.onboard = True
        self.shelf = dict(synced=[], at="")
        self.open()
        page = self.page
        page.click("#apply")
        expect(page.locator("#autoFlag")).to_be_visible()
        self.assertEqual(
            self.sent,
            [
                dict(
                    action="configure",
                    enabled=True,
                    speech=True,
                    combined=False,
                    recover=True,
                    budgetMB=1000,
                )
            ],
        )
        page.click("#auto")
        expect(page.locator("#autoRecover")).to_be_checked()
        page.uncheck("#autoSpeech")
        expect(page.locator("#autoRecover")).to_be_disabled()
        expect(page.locator("#autoRecover")).not_to_be_checked()
        page.click("#apply")
        expect(page.locator("#form")).to_be_hidden()
        self.assertFalse(self.sent[-1]["recover"])
        self.assertFalse(self.sent[-1]["speech"])

    def test_partial_setup_keeps_sync_without_speech(self):
        from playwright.sync_api import expect

        self.shelf = dict(synced=[], at="")
        self.onboard = True
        self.asr = False
        self.missing = ["asr"]
        self.page.add_init_script(
            "Object.defineProperty(navigator, 'platform', {get: () => 'MacIntel'})"
        )
        self.open()
        page = self.page
        expect(page.locator("#form")).to_be_hidden()
        expect(page.locator("#setupIssue")).to_contain_text("自动听写暂不可用")
        expect(page.locator("#setupIssue")).to_contain_text("setup-auto.command")
        expect(page.locator("#startCopy")).to_contain_text("已有字幕")
        page.click("#startAuto")
        expect(page.locator("#autoSpeech")).to_be_disabled()
        expect(page.locator("#onlineMedia")).to_be_hidden()
        page.click("#apply")
        expect(page.locator("#autoFlag")).to_be_visible()
        self.assertEqual(
            self.sent,
            [
                dict(
                    action="configure",
                    enabled=True,
                    speech=False,
                    combined=False,
                    recover=False,
                    budgetMB=1000,
                )
            ],
        )

    def test_search_setup_failure_does_not_force_a_plan_or_suggest_searching_by_meaning(
        self,
    ):
        from playwright.sync_api import expect

        self.shelf = dict(synced=[], at="")
        self.onboard = True
        self.missing = ["search"]
        self.open()
        page = self.page
        expect(page.locator("#form")).to_be_hidden()
        expect(page.locator("#setupIssue")).to_contain_text("按意思查暂不可用")
        expect(page.locator("#start")).not_to_contain_text("按意思查")
        expect(page.locator("#startAuto")).to_be_visible()
        self.assertFalse(self.sent)

    def test_basic_mode_keeps_import_demo_and_setup_without_broken_actions(self):
        from playwright.sync_api import expect

        self.shelf = dict(synced=[], at="")
        self.sync = self.asr = False
        self.open()
        page = self.page
        expect(page.locator("#startAuto")).to_be_hidden()
        expect(page.locator("#startOnce")).to_be_hidden()
        expect(page.locator("#setupIssue")).to_contain_text("想同步抖音收藏")
        expect(page.locator("#start button.prime:visible")).to_have_count(1)
        expect(page.locator("#demo.prime")).to_be_visible()
        for entry in ("#paste", "#import", "#startOptions"):
            page.click(entry)
            expect(page.locator("#form")).to_be_visible()
            page.click("#xpop")
        self.assertFalse(self.sent)
        page.click("#demo")
        expect(page.locator("#start")).to_be_hidden()
        expect(page.locator("#q")).to_have_value("批量改字幕")
        expect(page.locator("#sync")).to_be_visible()
        self.assertEqual([r["action"] for r in self.sent], ["demo"])

    def test_all_components_unavailable_still_accessible_on_small_windows(self):
        from playwright.sync_api import expect

        self.shelf = dict(synced=[], at="")
        self.sync = self.asr = False
        self.onboard = True
        self.missing = ["sync", "search", "asr"]
        page = self.page
        page.add_init_script(
            "Object.defineProperty(navigator, 'platform', {get: () => 'Win32'})"
        )
        self.open()
        expect(page.locator("#setupIssue")).to_contain_text("setup-auto.bat")
        expect(page.locator("#form")).to_be_hidden()
        for width in (320, 390, 680, 960, 1280):
            page.set_viewport_size(dict(width=width, height=760))
            self.assertTrue(page.evaluate("document.body.scrollWidth <= innerWidth"))
            expect(page.locator("#demo")).to_be_in_viewport()
        self.assertFalse(self.sent)

    def test_first_run_compact_budget_shows_limits_and_can_be_changed(self):
        from playwright.sync_api import expect

        self.shelf = dict(synced=[], at="")
        self.onboard = True
        self.open()
        page = self.page
        for width in (320, 350, 950, 1280):
            page.set_viewport_size(dict(width=width, height=760))
            self.assertTrue(
                page.locator("#form").evaluate(
                    "e => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight + 1"
                )
            )
            expect(page.locator("#apply")).to_be_in_viewport()
            expect(page.locator("#skipAuto")).to_be_in_viewport()
        expect(page.locator("#mediaSummary")).to_contain_text("1000 MB")
        expect(page.locator("#mediaSummary")).to_contain_text("不下载整段视频")
        expect(page.locator("#budgetMB")).to_be_hidden()
        page.click("#mediaSummary")
        page.check("#autoCombined")
        page.fill("#budgetMB", "50")
        page.click("#mediaSummary")
        expect(page.locator("#mediaSummary")).to_contain_text("可能下载整段视频")
        page.click("#apply")
        expect(page.locator("#formError")).to_be_visible()
        expect(page.locator("#budgetMB")).to_be_visible()
        self.assertFalse(self.sent)
        page.uncheck("#autoCombined")
        page.fill("#budgetMB", "300")
        page.click("#mediaSummary")
        expect(page.locator("#mediaSummary")).to_contain_text("300 MB")
        page.click("#apply")
        expect(page.locator("#autoFlag")).to_be_visible()
        self.assertEqual(self.sent[0]["budgetMB"], 300)
        self.assertFalse(self.sent[0]["combined"])

    def test_no_auto_popup_for_existing_collection_or_disabled_first_run(self):
        from playwright.sync_api import expect

        self.onboard = True
        self.open()
        page = self.page
        expect(page.locator("#form")).to_be_hidden()
        self.shelf = dict(synced=[], at="")
        page.reload()
        expect(page.locator("#form")).to_be_visible()
        page.uncheck("#autoEnabled")
        expect(page.locator("#autoSpeech")).to_be_hidden()
        expect(page.locator("#apply")).to_have_text("暂不开启")
        page.click("#apply")
        expect(page.locator("#form")).to_be_hidden()
        self.assertFalse(self.sent)

    def test_missing_browser_does_not_offer_retry_or_change_saved_plan(self):
        from playwright.sync_api import expect

        self.onboard = True
        self.sync = False
        self.missing = ["sync"]
        self.auto.update(enabled=True, speech=True, paused=True)
        self.open()
        page = self.page
        expect(page.locator("#retryAuto")).to_be_hidden()
        page.click("#auto")
        expect(page.locator("#retryPlan")).to_be_hidden()
        expect(page.locator("#autoPlan .setupHint:visible")).to_contain_text(
            "保留原设置"
        )
        expect(page.locator("#apply")).to_have_text("关闭定时同步")
        expect(page.locator("#localIndex")).to_be_visible()
        page.click("#xpop")
        self.assertFalse(self.sent)

    def test_missing_speech_model_warns_before_downgrading_a_saved_plan(self):
        from playwright.sync_api import expect

        self.asr = False
        self.missing = ["asr"]
        self.auto.update(enabled=True, speech=True, paused=True)
        self.open()
        page = self.page
        expect(page.locator("#retryAuto")).to_be_hidden()
        page.click("#auto")
        expect(page.locator("#autoPlan")).to_contain_text("保留原设置")
        expect(page.locator("#autoSpeech")).to_be_disabled()
        expect(page.locator("#apply")).to_have_text("关闭听写并同步")
        page.click("#xpop")
        self.assertFalse(self.sent)
