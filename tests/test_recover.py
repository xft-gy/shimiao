"""Synthetic page events and a temporary library. No browser, network or model."""

import json
import threading
import unittest
from contextlib import ExitStack
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch

import audio_index
import audio_recovery
import browser_session
import douyin
import indexing
import server

if __package__:
    from . import test_audio_index as audio_fixture, test_auto_plan as plan
else:
    import test_audio_index as audio_fixture
    import test_auto_plan as plan


A, B, C, D, E = plan.A, plan.B, plan.C, plan.D, plan.E
HINT = "下次同步时可选本机听写"
DETAIL = "https://www-hj.douyin.com/aweme/v1/web/aweme/detail/"


def raw(key=A, *, size=42, allowed=True, **fields):
    item = audio_fixture.raw(size=size, allowed=allowed)
    item.update(aweme_id=key, duration=25000)
    return {**item, **fields}


def event(item, *, url=DETAIL, status=200):
    response = SimpleNamespace(
        status=status, json=lambda: dict(status_code=0, aweme_detail=item)
    )
    return SimpleNamespace(url=url, response=lambda: response)


class PageTests(unittest.TestCase):
    def lookup(self, *events, key=A, visible=A, ok=True, canceled=False):
        page = Mock(url="https://www.douyin.com/video/" + visible)

        def seek(*args):
            for request in events:
                page.on.call_args.args[1](request)
            return {"ok": ok}

        with patch.object(audio_recovery.player, "seek", seek):
            try:
                return audio_recovery.lookup(page, key, 25, lambda: canceled)
            finally:
                page.remove_listener.assert_called_once_with(*page.on.call_args.args)

    def test_current_page_must_confirm_both_video_and_audio(self):
        req = event(raw())
        track, note = self.lookup(event(raw(B)), req)
        self.assertEqual(track, audio_index.Track(audio_fixture.URL, 42, 25))
        self.assertEqual(note, "")
        for invalid in (
            event(raw(B)),
            event(raw(duration=31000)),
            event(raw(images=[{}])),
            event(raw(), url=DETAIL.replace("https:", "http:")),
            event(raw(), url=DETAIL.replace(".com/", ".com.invalid/")),
            event(raw(), url=DETAIL.replace("detail", "detail_other")),
        ):
            with self.subTest(request=invalid):
                self.assertIsNone(self.lookup(invalid)[0])

    def test_vetoes_are_not_undone_by_other_responses_or_mp4_fallback(self):
        valid = event(raw())
        combined = dict(
            format="mp4",
            download_addr={"data_size": 30, "url_list": [audio_fixture.URL]},
        )
        for invalid in (
            raw(allowed=False),
            raw(allowed=1),
            raw(video_control={}),
            raw(is_private=True),
            raw(extra={"drm": True}),
            raw(video=combined),
        ):
            veto = event(invalid)
            for events in ((veto,), (valid, veto), (veto, valid)):
                with self.subTest(item=invalid):
                    self.assertIsNone(self.lookup(*events)[0])

    def test_auth_page_change_or_stop_releases_listener(self):
        for status in (401, 403, 429):
            for allowed in (True, False):
                with self.subTest(status=status, allowed=allowed):
                    with self.assertRaises(audio_index.Pause):
                        self.lookup(
                            event(raw(allowed=allowed)), event(raw(), status=status)
                        )
        for args in (dict(ok=False), dict(visible=B), dict(canceled=True)):
            with self.assertRaises((douyin.SyncError, InterruptedError)):
                self.lookup(event(raw()), **args)


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        # Compose the existing isolated harness without rediscovering its tests.
        self.fx = plan.AutoPlanTests()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()
        self.page = Mock()
        self.worker = SimpleNamespace(
            context=None,
            stopping=threading.Event(),
            video_page=Mock(return_value=self.page),
            close_browser=Mock(),
        )
        self.responses = {}
        self.visited = []
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(
            patch.object(browser_session, "_call", lambda data, run: run(self.worker))
        )
        stack.enter_context(patch.object(audio_recovery.player, "seek", self.seek))

    def seek(self, page, key, *args):
        self.visited.append(key)
        page.url = "https://www.douyin.com/video/" + key
        page.on.call_args.args[1](self.responses.get(key, event(raw(key))))
        return {"ok": True}

    def seed(self, *keys):
        self.fx.rows = [plan.row(k, indexStatus=HINT) for k in keys]
        server._sync(False)
        self.fx.rows = [plan.row(E)]

    def test_old_settings_do_not_enable_recovery_and_limits_are_respected(self):
        prefs = dict(enabled=True, speech=True, combined=False, budgetMB=100)
        features = dict(sync=True, asr=True)
        self.assertFalse(indexing.options(dict(auto=prefs))["recover"])
        self.assertFalse(indexing.settings(prefs, features)["recover"])
        for change in (dict(recover=1), dict(recover=True, speech=False)):
            with self.assertRaises(ValueError):
                indexing.settings({**prefs, **change}, features)
        self.seed(A)
        self.fx.configure(speech=True)
        server._sync(False, recover=True)
        server._sync(True, recover=True, track_limit=1)
        server._sync(True, recover=True, local_only=True)
        self.assertFalse(self.visited)
        self.fx.remote.assert_not_called()

    def test_backfill_preserves_missing_membership_and_skips_archived_and_local(self):
        self.fx.rows = [
            plan.row(A, indexStatus=HINT),
            plan.row(B, indexStatus=HINT),
            plan.row(C, indexStatus=HINT, times=plan.CUES),
            plan.row(D, indexStatus=HINT),
        ]
        server._sync(False)
        server.edit(dict(action="archive", ids=[B], on=True))
        server.edit(dict(action="edit", ids=[A], note="本机备注"))
        server.edit(
            dict(
                action="import",
                text=json.dumps([plan.row("12345699", indexStatus=HINT)]),
            )
        )
        self.fx.put(D + ".srt", "1\n00:00:01,000 --> 00:00:03,000\n已有字幕")
        self.fx.rows = [plan.row(E)]
        self.fx.configure(speech=True, recover=True)
        self.assertFalse(server.job["error"])
        self.assertTrue(server.view["auto"]["recover"])
        self.assertEqual(self.visited, [A])
        self.fx.remote.assert_called_once()
        self.worker.close_browser.assert_called_once()
        self.assertTrue(server.allrows[A]["syncMissing"])
        self.assertEqual(server.allrows[A]["times"], plan.CUES)
        self.assertEqual(server.allrows[D]["indexSource"], "library")
        self.assertEqual(server.view["syncReview"]["received"], 1)
        self.assertEqual(server.view["coverage"]["timed"], 3)
        self.assertEqual(server.view["coverage"]["videos"], 5)
        self.assertNotIn(audio_fixture.URL, server.DB.read_text())
        server.init()
        self.fx.clock.now.return_value += timedelta(hours=12)
        server.schedule_once()
        self.fx.wait_job()
        self.assertEqual(self.visited, [A])
        self.assertEqual(server.shelf["state"]["by"][A]["note"], "本机备注")
        self.assertEqual(server.view["syncReview"]["missing"], 4)

    def test_current_listing_never_inherits_stale_permission(self):
        self.seed(A, B)
        denied = "作品未明确允许保存或受限，跳过音轨"
        self.fx.rows = [plan.row(A, indexStatus=denied), plan.row(B)]
        self.fx.tracks[B] = plan.track(B, 15)
        server.edit(dict(action="archive", ids=[B], on=True))
        server._sync(True, recover=True)
        self.assertNotIn(A, server.shelf["audioBacklog"])
        self.assertFalse(self.visited)
        self.fx.remote.assert_not_called()

    def test_track_outside_current_listing_cannot_bypass_recheck(self):
        self.seed(A)
        self.fx.tracks[A] = plan.track(A, 10)
        self.responses[A] = event(raw(allowed=False))
        server._sync(True, recover=True)
        self.assertEqual(self.visited, [A])
        self.fx.remote.assert_not_called()
        self.assertFalse(server.allrows[A]["times"])
        self.assertNotIn(A, server.shelf["audioBacklog"])

    def test_revoked_and_unavailable_audio_never_use_combined(self):
        self.seed(A, B)
        self.responses = {A: event(raw(allowed=False)), B: event(raw(B, video={}))}
        server._sync(True, combined=True, recover=True)
        self.assertEqual(server.view["coverage"]["gaps"]["blocked"], 1)
        self.assertEqual(server.view["coverage"]["gaps"]["combined"], 1)
        self.assertFalse(server.shelf.get("audioBacklog"))
        server.init()
        server._sync(True, combined=True, recover=True)
        self.assertEqual(self.visited, [A, B])
        self.fx.remote.assert_not_called()

    def test_older_database_retries_temporary_failure_on_next_poll(self):
        self.seed(A)
        server.commit({k: v for k, v in server.shelf.items() if k != "audioBacklog"})
        self.fx.remote.side_effect = [OSError(plan.SECRET), plan.CUES]
        server._sync(True, recover=True)
        self.assertNotIn(plan.SECRET, server.DB.read_text())
        server.init()
        server._sync(True, recover=True)
        self.assertEqual(self.visited, [A, A])
        self.assertTrue(server.allrows[A]["times"])
        self.assertNotIn(A, server.shelf.get("audioBacklog", []))

    def test_budget_shared_with_new_list_and_exact_fit_stops_more_pages(self):
        self.seed(A, B, C)
        self.fx.tracks[E] = plan.track(E, 100_000_000 - 30)
        self.responses = {A: event(raw(size=31)), B: event(raw(B, size=30))}
        server._sync(True, recover=True, budget_mb=100)
        self.assertEqual(self.visited, [A, B])
        self.assertEqual(
            [c.args[0].size for c in self.fx.remote.call_args_list], [99_999_970, 30]
        )
        self.assertFalse(server.allrows[A]["times"])
        self.assertTrue(server.allrows[B]["times"])
        self.assertFalse(server.allrows[C]["times"])

    def test_failed_attempt_counts_against_budget_but_remains_retryable(self):
        self.seed(A, B, C)
        self.responses = {
            A: event(raw(A, size=60_000_000)),
            B: event(raw(B, size=60_000_000)),
            C: event(raw(C, size=40_000_000)),
        }
        self.fx.remote.side_effect = [OSError(plan.SECRET), plan.CUES]
        _, bad = server._sync(True, recover=True, budget_mb=100)
        self.assertFalse(bad)
        self.assertEqual(
            [c.args[0].size for c in self.fx.remote.call_args_list],
            [60_000_000, 40_000_000],
        )
        self.assertTrue(server.allrows[C]["times"])
        server.init()
        self.assertEqual(
            list(indexing.recovery_candidates(server.shelf, {E: None})), [A, B]
        )

    def test_oversize_combined_movie_is_not_remembered_as_separate_audio(self):
        self.fx.rows = [plan.row(A), plan.row(B)]
        self.fx.tracks = {
            A: plan.track(A, 2_000_000),
            B: plan.track(B, 2_000_000, True),
        }
        server._sync(True, combined=True, budget_mb=1)
        self.assertEqual(server.shelf["audioBacklog"], [A])
        self.fx.remote.assert_not_called()
        self.fx.rows = [plan.row(E)]
        self.fx.tracks.clear()
        server._sync(True, recover=True, combined=True)
        self.assertEqual(self.visited, [A])
        self.assertTrue(server.allrows[A]["times"])
        self.assertFalse(server.allrows[B]["times"])

    def test_three_temporary_failures_pause_jobs_and_release_browser(self):
        self.seed(A, B, C, D)
        self.fx.remote.side_effect = OSError(plan.SECRET)
        self.fx.configure(speech=True, recover=True)
        self.assertEqual(self.visited, [A, B, C])
        self.assertTrue(server.job["error"])
        self.assertTrue(server.view["auto"]["paused"])
        self.assertFalse(server.job["recovering"])
        self.worker.close_browser.assert_called_once()
        self.assertNotIn(plan.SECRET, server.DB.read_text() + server.job["label"])

    def test_cancel_stops_new_lookups_and_keeps_completed_audio(self):
        self.seed(A, B, C)

        def cancel_second(*args):
            if len(self.visited) == 2:
                server.edit(dict(action="cancel"))
            return plan.CUES

        self.fx.remote.side_effect = cancel_second
        self.fx.configure(speech=True, recover=True)
        self.assertEqual(self.visited, [A, B])
        self.worker.close_browser.assert_called_once()
        self.assertTrue(server.view["auto"]["paused"])
        self.assertFalse(server.job["recovering"])
        server.init()
        self.assertTrue(server.allrows[A]["times"])
        self.assertFalse(server.allrows[B]["times"])
        self.assertFalse(server.allrows[C]["times"])

    def test_recovery_stops_before_opening_old_works_under_another_login(self):
        self.seed(A)
        server.shelf["profileTag"] = "original"
        with patch.object(browser_session.douyin, "_profile", return_value="different"):
            with self.assertRaisesRegex(browser_session.douyin.SyncError, "账号"):
                server._recover_audio({A: 25}, 1000)
        self.assertEqual(self.visited, [])
        self.worker.close_browser.assert_called_once()
        self.fx.remote.assert_not_called()

    def test_rate_limit_closes_only_the_temporary_tab_and_pauses(self):
        self.seed(A, B)
        self.worker.context = Mock()
        self.worker.context.new_page.return_value = self.page
        self.responses[A] = event(raw(), status=429)
        self.fx.configure(speech=True, recover=True)
        self.assertTrue(server.view["auto"]["paused"])
        self.assertTrue(server.job["error"])
        self.assertFalse(server.job["recovering"])
        self.assertEqual(self.visited, [A])
        self.fx.remote.assert_not_called()
        self.page.close.assert_called_once()
        self.worker.close_browser.assert_not_called()
        self.worker.context.close.assert_not_called()
