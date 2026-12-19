"""自动索引的离线回归测试。使用临时资料库、模拟时钟及合成清单。"""

import json
import os
import threading
import unittest
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, Mock, patch

import audio_index
import indexing
import server

A, B, C, D, E = ("12345671", "12345672", "12345673", "12345674", "12345675")
NOW = datetime(2026, 1, 2, 10, 15, 0)
CUES = [{"start": 1, "end": 3, "text": "测试听写"}]
SECRET = "synthetic-token"


def row(key, **fields):
    return {"id": key, "kind": "video", "duration": 25, **fields}


def track(key, size, combined=False):
    return audio_index.Track(
        f"https://media.invalid/{key}?{SECRET}", size, 25, combined
    )


class PolicyTests(unittest.TestCase):
    def test_snapshot_keeps_original_baseline_across_different_partial_results(self):
        base = [str(10000000 + n) for n in range(900)]
        shelf = {"synced": base.copy(), "at": "old"}
        first = [*base[:60], *(str(20000000 + n) for n in range(120))]
        indexing.record_sync(shelf, first + [first[-1]], "first")
        summary = indexing.sync_review(shelf)
        self.assertEqual(summary["received"], 180)
        self.assertEqual(summary["previous"], 900)
        self.assertEqual(summary["missing"], 840)
        self.assertEqual(summary["added"], 120)
        self.assertEqual(summary["retained"], 1020)
        self.assertTrue(summary["pending"])
        self.assertFalse(summary["canRestore"])
        # Replaying this exact observation changes neither ordering nor counts.
        replay = json.loads(json.dumps(shelf))
        indexing.record_sync(replay, first, "first")
        self.assertEqual(replay, shelf)
        indexing.record_sync(replay, [*first, B], "second")
        again = indexing.sync_review(replay)
        self.assertEqual(replay["syncSnapshot"]["baseline"], base)
        self.assertEqual(again["baselineAt"], "old")
        self.assertEqual(again["added"], 121)
        self.assertEqual(again["missing"], 840)
        self.assertEqual(again["retained"], 1021)
        self.assertNotEqual(again["token"], summary["token"])
        with self.assertRaises(ValueError):
            indexing.record_sync(replay, [], "third")
        self.assertEqual(again, indexing.sync_review(replay))

    def test_coverage_is_exclusive_and_scoped_to_current_videos(self):
        rows = {
            A: row(A, live=True, times=CUES, chapters=CUES, local=True),
            B: row(B, live=True, chapters=CUES, transcript="原文"),
            C: row(C, live=True, transcript="文章", local=True),
            D: row(D, live=True),
            E: row(E, live=False),
            "image": row("image", kind="image", live=True),
            "article": row("article", kind="article", live=True),
            "demo": row("demo", demo=True, live=True),
        }
        self.assertEqual(
            indexing.coverage(rows, {A, B, C, E}),
            {
                "videos": 4,
                "timed": 1,
                "chaptersOnly": 1,
                "plainOnly": 1,
                "metadataOnly": 1,
                "localReady": 2,
                "screenOnly": 0,
                "gaps": dict(track=0, combined=0, blocked=0, silent=0, other=3),
            },
        )

    def test_options_and_limits(self):
        self.assertFalse(indexing.due(indexing.options({}), NOW))
        options = {"enabled": True, "speech": True, "combined": True, "budgetMB": 100}
        features = {"sync": True, "asr": True}
        for change in (
            {"enabled": 1},
            {"speech": 1},
            {"speech": False},
            {"combined": "true"},
            {"budgetMB": 99},
            {"budgetMB": 10001},
            {"budgetMB": 200.5},
            {"budgetMB": True},
        ):
            with self.subTest(change=change), self.assertRaises(ValueError):
                indexing.settings({**options, **change}, features)
        for feature in features:
            with self.assertRaises(ValueError):
                indexing.settings(options, {**features, feature: False})
        self.assertTrue(indexing.due(indexing.settings(options, features), NOW))

    def test_exact_budget_prefers_separate_audio_then_smallest_combined(self):
        items = {k: row(k) for k in (A, B, C, D)}
        tracks = {
            A: track(A, 5, True),
            B: track(B, 4, True),
            C: track(C, 6),
            D: track(D, 1, True),
        }
        queue, imported, deferred = indexing.plan(
            {"items": items}, items, {}, tracks, True, 11
        )
        self.assertEqual(list(queue), [C, D, B])
        self.assertEqual((imported, deferred), (0, 1))
        self.assertIn("预算", items[A]["indexStatus"])


class AutoPlanTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ))
        for key in ("SHIMIAO_LIBRARY", "SHIMIAO_LOCAL_AUTO"):
            os.environ.pop(key, None)
        root = Path(stack.enter_context(TemporaryDirectory())).resolve()
        data = root / "data"
        self.library = root / "synthetic-library"
        self.library.mkdir()
        stack.callback(os.umask, os.umask(0o077))
        stack.enter_context(
            patch.multiple(
                server,
                DATA=data,
                DB=data / "shelf.json",
                shelf={},
                allrows={},
                view={},
                local_ready=set(),
                job=dict(server.job, busy=False, reading=False, error=False, rev=0),
                player_status=dict(server.player_status, busy=False),
                scheduler_exit=threading.Event(),
                stop=threading.Event(),
                job_thread=None,
            )
        )
        self.rows = [row(A)]
        self.tracks = {}
        self.clock = stack.enter_context(patch.object(indexing, "datetime"))
        self.clock.now.return_value = NOW
        self.sync = Mock(side_effect=self.read_list)
        self.remote = Mock(return_value=CUES)
        self.local = Mock(return_value=CUES)
        self.model = Mock(return_value=True)
        stack.enter_context(patch.object(server.browser_session, "sync", self.sync))
        stack.enter_context(patch.object(server.browser_session, "shutdown"))
        stack.enter_context(patch.object(audio_index, "process", self.remote))
        stack.enter_context(patch.object(server.timing, "available", self.model))
        stack.enter_context(patch.object(server.timing, "transcribe", self.local))
        stack.enter_context(patch.object(server, "importlib"))
        server.importlib.util.find_spec.return_value = object()
        server.init()

    def read_list(self, data, progress, stop, audio=None):
        if audio is not None:
            for key, handle in self.tracks.items():
                if not handle.combined or audio.combined:
                    audio[key] = handle
        progress(len(self.rows))
        return {"items": self.rows, "status": "end", "at": NOW.isoformat()}

    def put(self, name, content="stand-in"):
        os.environ["SHIMIAO_LIBRARY"] = str(self.library)
        path = self.library / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf8")
        return path

    def test_one_time_remote_limit_independent_of_local_and_schedule(self):
        self.rows = [row(A), row(B), row(C), row(D)]
        self.tracks = {A: track(A, 15), B: track(B, 11), C: track(C, 10, True)}
        self.put(D + ".mp4")
        for change in (
            dict(trackLimit=True),
            dict(trackLimit=-1),
            dict(trackLimit=4),
            dict(budgetMB=99),
            dict(combined=1),
        ):
            with self.assertRaises(ValueError):
                server.edit(dict(action="sync_audio", **change))
        self.sync.assert_not_called()
        server.edit(
            dict(action="sync_audio", trackLimit=1, budgetMB=100, combined=True)
        )
        self.wait_job()
        self.assertFalse(server.job["error"])
        self.remote.assert_called_once()
        self.assertEqual(self.remote.call_args.args[0], self.tracks[B])
        self.local.assert_called_once()
        self.assertEqual(
            [k for k in (A, B, C, D) if server.allrows[k]["times"]], [B, D]
        )
        self.assertNotIn("auto", server.shelf)
        self.assertNotIn(SECRET, server.DB.read_text())
        server.edit(dict(action="sync_audio", trackLimit=5))
        self.wait_job()
        self.assertFalse(server.allrows[C]["times"])
        self.assertTrue(server.allrows[A]["times"])
        self.assertFalse(self.sync.call_args.kwargs["audio"].combined)
        server.edit(dict(action="sync_audio", trackLimit=1, combined=True))
        self.wait_job()
        self.assertTrue(server.allrows[C]["times"])

    def test_screen_is_a_separate_local_source_and_not_reprocessed(self):
        self.local.return_value = []
        self.put(A + ".mp4")
        self.rows = [row(A, indexStatus="作品未明确允许保存或受限，跳过音轨")]
        with (
            patch.object(server.screen_text, "enabled", return_value=True),
            patch.object(server.screen_text, "scan", return_value=CUES) as ocr,
        ):
            server._sync(False)
            self.assertEqual(server.view["coverage"]["gaps"]["blocked"], 1)
            server._sync(True, local_only=True)
            self.tracks = {A: track(A, 10)}
            server._sync(True)
            ocr.assert_called_once()
        self.remote.assert_not_called()
        self.local.assert_called_once()
        server.init()
        self.assertEqual(server.view["coverage"]["screenOnly"], 1)
        self.assertEqual(server.view["coverage"]["timed"], 0)
        self.assertEqual(server.view["coverage"]["gaps"]["silent"], 1)
        self.assertEqual(server.allrows[A]["screen"], CUES)
        self.assertFalse(server.allrows[A]["times"])

    def wait_job(self):
        worker = server.job_thread
        self.assertIsNotNone(worker)
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertFalse(server.job["busy"])

    def configure(self, **options):
        req = {
            "action": "configure",
            "enabled": True,
            "combined": False,
            "speech": False,
            "budgetMB": 100,
        }
        req.update(options)
        with server.lock:
            server.edit(req)
        if req["enabled"]:
            self.wait_job()

    def test_empty_speech_not_transferred_each_poll_and_prepares_search(self):
        self.tracks = {A: track(A, 10)}
        self.remote.return_value = []
        with patch.object(server.search_engine, "prepare") as builder:
            self.configure(speech=True)
            self.assertEqual(self.remote.call_count, 1)
            self.assertEqual(
                server.shelf["items"][A]["indexStatus"], "未识别到有效中文语音"
            )
            builder.assert_called_once_with(server.DATA, server.view["items"])
            server.init()
            self.clock.now.return_value += timedelta(hours=12)
            server.schedule_once()
            self.wait_job()
            self.assertEqual(self.remote.call_count, 1)
            self.assertNotIn(A, server.shelf.get("audioBacklog", ()))
            self.assertEqual(builder.call_count, 2)
            self.remote.return_value = CUES
            server._sync(True)
            self.assertEqual(self.remote.call_count, 2)
            self.assertEqual(server.shelf["items"][A]["times"], CUES)

    def test_enable_immediately_repeat_then_disable(self):
        server.schedule_once()
        self.sync.assert_not_called()
        self.configure()
        self.assertFalse(server.job["error"])
        self.assertIsNone(self.sync.call_args.kwargs["audio"])
        self.assertEqual(server.shelf["synced"], [A])
        server.init()
        auto = server.view["auto"]
        self.assertEqual(auto["lastAt"], NOW.isoformat())
        self.assertEqual(auto["nextAt"], (NOW + timedelta(hours=12)).isoformat())
        self.clock.now.return_value = NOW + timedelta(hours=12, seconds=-1)
        server.schedule_once()
        self.assertEqual(self.sync.call_count, 1)
        self.clock.now.return_value += timedelta(seconds=1)
        self.rows = [row(B)]
        for obj in (server.job, server.player_status):
            with patch.dict(obj, busy=True):
                server.schedule_once()
        self.assertEqual(self.sync.call_count, 1)
        server.schedule_once()
        self.wait_job()
        self.assertEqual(server.shelf["synced"], [B, A])
        self.assertEqual(server.view["coverage"]["videos"], 2)
        self.assertTrue(server.allrows[A]["live"])
        self.assertTrue(server.allrows[A]["syncMissing"])
        self.assertFalse(server.allrows[B]["syncMissing"])
        self.assertIn("未读到", server.job["label"])
        self.assertTrue(server.view["syncReview"]["pending"])
        self.assertFalse(server.view["auto"]["paused"])
        for _ in range(4):
            server.schedule_once()
        self.assertEqual(self.sync.call_count, 2)
        self.configure(enabled=False)
        self.clock.now.return_value += timedelta(days=2)
        server.schedule_once()
        self.assertEqual(self.sync.call_count, 2)
        self.assertFalse(server.view["auto"]["enabled"])

    def test_local_readiness_for_retained_files_survives_a_partial_sync(self):
        self.rows = [row(A), row(B)]
        source = self.put(A + ".mp4")
        server._sync(False)
        self.assertEqual(server.view["coverage"]["localReady"], 1)
        self.rows = [row(B)]
        server._sync(False)
        self.assertEqual(server.view["coverage"]["localReady"], 1)
        self.assertTrue(server.allrows[A]["syncMissing"])
        source.unlink()
        self.rows = [row(A), row(B)]
        server._sync(False)
        self.assertEqual(server.view["coverage"]["localReady"], 0)

    def test_missing_then_reappearing_keeps_annotations_without_fetching_absentees(
        self,
    ):
        self.rows = [row(A), row(B, times=CUES), row(C, kind="article")]
        server._sync(False)
        server.edit(dict(action="edit", ids=[B], note="标记"))
        server.edit(dict(action="mark", ids=[B], start=1, end=3, name="片段"))
        self.rows = [row(C, kind="article"), row(D)]
        self.tracks = {A: track(A, 1), D: track(D, 2)}
        self.configure(speech=True)
        self.remote.assert_called_once()
        self.assertEqual(self.remote.call_args.args[0], self.tracks[D])
        self.assertEqual(server.view["count"], 4)
        self.assertEqual(server.view["coverage"]["timed"], 2)
        self.assertEqual(server.view["coverage"]["videos"], 3)
        observed = server.view["syncReview"]
        self.assertTrue(observed["pending"])
        server.init()
        self.assertEqual(server.view["syncReview"], observed)
        server._sync(True, local_only=True)
        self.assertEqual(server.view["syncReview"], observed)
        self.rows = [row(A), row(B), row(C, kind="article"), row(D)]
        self.clock.now.return_value += timedelta(hours=12)
        server.schedule_once()
        self.wait_job()
        self.assertEqual(self.remote.call_count, 2)
        self.assertEqual(self.remote.call_args.args[0], self.tracks[A])
        self.assertFalse(server.view["syncReview"]["pending"])
        self.assertEqual(server.view["syncReview"]["missing"], 0)
        self.assertEqual(server.view["coverage"]["timed"], 3)
        self.assertEqual(server.shelf["state"]["by"][B]["marks"][0]["name"], "片段")
        self.assertEqual(server.shelf["state"]["by"][B]["note"], "标记")
        self.assertEqual(server.shelf["items"][B]["times"], CUES)
        with self.assertRaises(ValueError):
            server.edit(dict(action="accept_sync", token=observed["token"]))

    def test_accept_and_restore_only_change_membership_not_items_or_plan(self):
        self.rows = [row(A, times=CUES), row(B), row(C)]
        self.configure()
        self.rows = [row(B), row(D)]
        server._sync(False)
        req = dict(action="accept_sync", token=server.view["syncReview"]["token"])
        before = server.DB.read_bytes()
        for invalid in (None, "", "stale"):
            with self.assertRaises(ValueError):
                server.edit(dict(req, token=invalid))
        for busy in (server.job, server.player_status):
            with patch.dict(busy, busy=True), self.assertRaises(ValueError):
                server.edit(req)
        self.assertEqual(before, server.DB.read_bytes())
        plan = server.view["auto"].copy()
        accepted = server.edit(req)["syncReview"]
        self.assertTrue(accepted["canRestore"])
        self.assertFalse(accepted["pending"])
        self.assertEqual(server.shelf["synced"], [B, D])
        self.assertEqual(accepted["missing"], 2)
        self.assertFalse(server.allrows[A]["live"])
        self.assertTrue(server.allrows[A]["syncMissing"])
        self.assertEqual(server.view["coverage"]["timed"], 0)
        self.assertTrue(server.shelf["items"][A]["times"])
        with self.assertRaises(ValueError):
            server.edit(req)
        server.init()
        server._sync(False)
        self.assertTrue(server.view["syncReview"]["canRestore"])
        self.assertEqual(server.shelf["synced"], [B, D])
        server.edit(dict(action="edit", ids=[A], note="后来补的备注"))
        restore = dict(action="restore_sync", token=server.view["syncReview"]["token"])
        restored = server.edit(restore)["syncReview"]
        self.assertTrue(restored["pending"])
        self.assertEqual(server.shelf["synced"], [B, D, A, C])
        self.assertEqual(server.view["coverage"]["timed"], 1)
        self.assertEqual(server.shelf["state"]["by"][A]["note"], "后来补的备注")
        self.assertEqual(server.view["auto"], plan)
        with self.assertRaises(ValueError):
            server.edit(restore)

    def test_reappearing_after_accept_and_new_loss_uses_the_new_baseline(self):
        self.rows = [row(A), row(B), row(C)]
        server._sync(False)
        self.rows = [row(C)]
        server._sync(False)
        server.edit(
            dict(action="accept_sync", token=server.view["syncReview"]["token"])
        )
        self.rows = [row(A), row(C)]
        server._sync(False)
        undo = server.view["syncReview"]
        self.assertTrue(undo["canRestore"])
        self.assertEqual(undo["missing"], 1)
        self.assertEqual(server.shelf["synced"], [A, C])
        self.rows = [row(A)]
        server._sync(False)
        self.assertEqual(server.view["syncReview"]["previous"], 2)
        self.assertFalse(server.view["syncReview"]["canRestore"])
        self.assertTrue(server.view["syncReview"]["pending"])
        self.assertEqual(server.shelf["synced"], [A, C])
        self.assertFalse(server.allrows[B]["live"])
        with self.assertRaises(ValueError):
            server.edit(dict(action="restore_sync", token=undo["token"]))

    def test_empty_batch_keeps_pending_snapshot_and_pauses_plan(self):
        self.rows = [row(A), row(B)]
        self.configure()
        self.rows = [row(A)]
        server._sync(False)
        pending = server.view["syncReview"]
        self.rows = []
        self.clock.now.return_value += timedelta(hours=12)
        server.schedule_once()
        self.wait_job()
        self.assertTrue(server.job["error"])
        self.assertTrue(server.view["auto"]["paused"])
        self.assertEqual(server.view["syncReview"], pending)
        self.assertEqual(server.shelf["synced"], [A, B])
        self.clock.now.return_value += timedelta(hours=24)
        server.schedule_once()
        self.assertEqual(self.sync.call_count, 3)

    def test_library_and_remote_share_one_plan(self):
        self.rows = [row(k) for k in (A, B, C, D, E)]
        self.tracks = {
            A: track(A, 1),
            B: track(B, 1, True),
            C: track(C, 60_000_000),
            D: track(D, 40_000_000, True),
            E: track(E, 40_000_001, True),
        }
        self.put(f"{A}.srt", "1\n00:00:01,000 --> 00:00:03,000\n本机字幕")
        movie = self.put(f"{B}/video.mp4")
        self.put(f"{B}/transcript.txt", "--- 转写 ---\n本机文稿")
        self.configure(speech=True, combined=True)
        self.assertFalse(server.job["error"])
        self.assertTrue(self.sync.call_args.kwargs["audio"].combined)
        self.assertEqual(
            [c.args[0] for c in self.remote.call_args_list],
            [self.tracks[C], self.tracks[D]],
        )
        self.local.assert_called_once()
        self.assertEqual(self.local.call_args.args[0], movie)
        server.init()
        self.assertEqual(
            [server.allrows[k]["indexSource"] for k in (A, B, C, D, E)],
            ["library", "local", "audio", "combined", ""],
        )
        self.assertEqual(server.allrows[B]["transcript"], "本机文稿")
        self.assertEqual(server.view["coverage"]["timed"], 4)
        self.assertIn("预算", server.allrows[E]["indexStatus"])
        saved = server.DB.read_text("utf8") + json.dumps(server.view)
        self.assertNotIn(self.library.name, saved)
        self.assertNotIn(SECRET, saved)
        self.clock.now.return_value += timedelta(hours=12)
        server.schedule_once()
        self.wait_job()
        self.assertEqual(self.remote.call_count, 3)
        self.assertEqual(self.remote.call_args.args[0], self.tracks[E])
        self.assertEqual(server.view["coverage"]["timed"], 5)
        self.local.assert_called_once()

    def test_local_only_startup_does_not_contact_browser(self):
        server.edit({"action": "import", "text": json.dumps(self.rows)})
        self.put(f"{A}.mp4")
        os.environ["SHIMIAO_LOCAL_AUTO"] = "1"
        http = MagicMock()
        http.__enter__.return_value = http
        http.serve_forever.side_effect = self.wait_job
        with (
            patch.object(server, "ThreadingHTTPServer", return_value=http),
            patch("builtins.print"),
        ):
            server.serve(False)
        self.local.assert_called_once()
        self.sync.assert_not_called()
        self.remote.assert_not_called()
        self.assertEqual(server.allrows[A]["indexSource"], "local")
        self.assertFalse(server.view["auto"]["enabled"])

    def test_without_speech_only_reads_subtitles_and_transcript(self):
        self.rows.append(row(B))
        self.put(f"{A}.srt", "1\n00:00:01,000 --> 00:00:03,000\n已有字幕")
        self.put(f"{B}.mp4")
        self.put(f"{B}/transcript.txt", "文字稿")
        self.configure()
        self.assertEqual(server.view["coverage"]["timed"], 1)
        self.assertEqual(server.view["coverage"]["localReady"], 1)
        self.assertEqual(server.view["coverage"]["plainOnly"], 1)
        self.local.assert_not_called()
        self.remote.assert_not_called()

    def test_combined_sources_require_explicit_opt_in(self):
        self.tracks = {A: track(A, 10, True)}
        self.configure(speech=True)
        self.assertFalse(self.sync.call_args.kwargs["audio"].combined)
        self.remote.assert_not_called()
        self.assertEqual(server.view["coverage"]["metadataOnly"], 1)
        self.configure(speech=True, combined=True)
        self.remote.assert_called_once()
        self.assertEqual(server.allrows[A]["indexSource"], "combined")

    def test_missing_model_pauses_before_network_access(self):
        self.configure(speech=True)
        self.model.return_value = False
        self.clock.now.return_value += timedelta(hours=12)
        server.schedule_once()
        self.wait_job()
        self.sync.assert_called_once()
        self.assertTrue(server.view["auto"]["paused"])
        self.assertTrue(server.job["error"])
        self.assertIn("模型", server.job["label"])
        self.configure(enabled=False)
        self.assertFalse(server.view["auto"]["enabled"])

    def test_remote_pause_still_processes_local_then_manual_retry(self):
        self.rows = [row(A), row(B)]
        self.put(f"{B}.mp4")
        self.tracks = {A: track(A, 10)}
        self.remote.side_effect = audio_index.Pause(SECRET)
        self.configure(speech=True)
        self.assertTrue(server.view["auto"]["paused"])
        self.assertTrue(server.job["error"])
        self.assertEqual(server.allrows[B]["indexSource"], "local")
        server.init()
        self.clock.now.return_value += timedelta(days=2)
        server.schedule_once()
        self.sync.assert_called_once()
        self.remote.side_effect = None
        server.edit({"action": "retry_auto"})
        self.wait_job()
        self.assertEqual(server.view["coverage"]["timed"], 2)
        self.assertFalse(server.view["auto"]["paused"])
        self.local.assert_called_once()

    def test_cancel_pauses_plan_and_discards_inflight_item(self):
        self.rows = [row(A), row(B)]
        self.tracks = {A: track(A, 1), B: track(B, 2)}

        def stop_second(handle, progress, stop):
            if handle == self.tracks[B]:
                server.edit({"action": "cancel"})
            return CUES

        self.remote.side_effect = stop_second
        self.configure(speech=True)
        server.init()
        self.assertTrue(server.view["auto"]["paused"])
        self.assertEqual(server.view["auto"]["nextAt"], "")
        self.assertTrue(server.allrows[A]["full"])
        self.assertFalse(server.allrows[B]["full"])
        self.clock.now.return_value += timedelta(days=2)
        server.schedule_once()
        self.sync.assert_called_once()

    def test_failed_login_pauses_and_keeps_the_previous_list(self):
        self.configure()
        self.sync.side_effect = server.douyin.SyncError("登录失效")
        self.clock.now.return_value += timedelta(hours=12)
        server.schedule_once()
        self.wait_job()
        self.assertTrue(server.view["auto"]["paused"])
        self.assertTrue(server.job["error"])
        self.assertEqual(server.shelf["synced"], [A])
