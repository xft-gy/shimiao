"""隔离的清单、听写和原作定位测试。不会启动浏览器、联网或调用模型。"""

import json
import os
import threading
import unittest
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import server


A, B, C, D = "12345671", "12345672", "12345673", "12345674"
CHAPTER = {"start": 8, "end": 16, "text": "一个章节"}
CAPTION = {"start": 8.5, "end": 10, "text": "原作字幕"}
SPEECH = {"start": 9, "end": 11, "text": "听写结果"}
SECRET = "synthetic-private-token"


def row(key, **fields):
    return {"id": key, "kind": "video", "duration": 30, **fields}


def track(key):
    return server.audio_index.Track(f"https://media.invalid/{key}?{SECRET}", 1234, 30)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        directory = Path(stack.enter_context(TemporaryDirectory()))
        stack.callback(os.umask, os.umask(0o077))
        self.rows = [row(A, chapters=[CHAPTER])]
        self.sync = Mock(side_effect=self.read_list)
        self.seek = Mock(return_value=dict(ok=True, actual=8.1, message="已定位"))
        self.process = Mock(return_value=[SPEECH])
        stack.enter_context(
            patch.multiple(
                server,
                DATA=directory,
                DB=directory / "shelf.json",
                shelf={},
                allrows={},
                view={},
                stop=threading.Event(),
                job=dict(server.job, busy=False, reading=False, rev=0),
                job_thread=None,
                player_status=dict(server.player_status, busy=False, rev=0),
            )
        )
        stack.enter_context(patch.object(server.browser_session, "sync", self.sync))
        stack.enter_context(patch.object(server.browser_session, "seek", self.seek))
        stack.enter_context(patch.object(server.audio_index, "process", self.process))
        stack.enter_context(patch.object(server.timing, "available", return_value=True))
        server.init()

    def read_list(self, data, progress, stop, audio=None):
        progress(len(self.rows))
        if audio is not None:
            audio.update({r["id"]: track(r["id"]) for r in self.rows})
        return dict(status="end", items=self.rows, at="2026-01-02T12:34:56")

    def launch(self, mode):
        server.edit({"action": mode})
        server.job_thread.join(timeout=5)
        self.assertFalse(server.job_thread.is_alive())
        self.assertFalse(server.job["busy"])
        self.assertFalse(server.job["reading"])

    def seek_chapter(self):
        # 同步执行定位回调，避免轮询计时和残留后台线程。
        inline = SimpleNamespace(
            Thread=lambda target, **kw: SimpleNamespace(start=target)
        )
        with patch.object(server, "threading", inline):
            return server.edit(dict(action="seek", ids=[A], start=8, end=16))

    def test_failed_login_or_incomplete_sync_preserves_snapshot(self):
        self.launch("sync")
        self.assertFalse(server.job["error"])
        self.assertIsNone(self.sync.call_args.kwargs["audio"])
        before = server.DB.read_bytes()
        self.sync.side_effect = [
            server.douyin.SyncError("请先登录"),
            dict(status="timeout", items=[row(B)]),
            dict(status="end", items=[]),
        ]
        for _ in range(3):
            self.launch("sync")
            self.assertTrue(server.job["error"])
            self.assertEqual(server.DB.read_bytes(), before)
            self.assertEqual(server.shelf["synced"], [A])
        self.process.assert_not_called()

    def test_cancel_after_last_page_keeps_previous_snapshot(self):
        server._sync(False)
        before = server.DB.read_bytes()
        self.rows = [row(B)]

        def cancel_before_save(*args, **kwargs):
            result = self.read_list(*args, **kwargs)
            server.edit({"action": "cancel"})
            return result

        self.sync.side_effect = cancel_before_save
        with self.assertRaises(InterruptedError):
            server._sync(True)
        self.assertEqual(server.DB.read_bytes(), before)
        self.assertEqual(server.shelf["synced"], [A])
        self.process.assert_not_called()

    def test_existing_local_and_web_cues_skip_audio(self):
        local = [dict(CAPTION, text="手动校对", start=7)]
        server.edit({"action": "import", "text": json.dumps([row(A, times=local)])})
        server.edit({"action": "edit", "ids": [A], "note": "本地笔记"})
        self.rows = [
            row(A, times=[CAPTION], indexSource="captions"),
            row(B, times=[CAPTION], indexSource="captions"),
            row(C),
        ]
        for _ in range(2):
            _, error = server._sync(True)
            self.assertFalse(error)
            server.init()
        self.process.assert_called_once()
        self.assertEqual(self.process.call_args.args[0], track(C))
        items = server.shelf["items"]
        self.assertEqual(items[A]["times"], local)
        self.assertEqual(items[A]["indexSource"], "")
        self.assertEqual(server.shelf["state"]["by"][A]["note"], "本地笔记")
        self.assertEqual(items[B]["indexSource"], "captions")
        self.assertEqual(items[C]["indexSource"], "audio")
        self.assertNotIn(SECRET, server.DB.read_text("utf-8"))

    def test_cancel_discards_inflight_result_then_resumes(self):
        self.rows = [row(A), row(B), row(C)]

        def cancel_second(source, progress, stop):
            if source == track(B):
                server.edit({"action": "cancel"})
            return [SPEECH]

        self.process.side_effect = cancel_second
        self.launch("sync_audio")
        server.init()
        self.assertEqual(server.shelf["synced"], [A, B, C])
        self.assertEqual(server.allrows[A]["times"], [SPEECH])
        self.assertFalse(server.allrows[B]["times"])
        self.assertFalse(server.allrows[C]["times"])
        self.process.side_effect = None
        self.launch("sync_audio")
        self.assertFalse(server.job["error"])
        calls = [call.args[0] for call in self.process.call_args_list]
        self.assertEqual(calls, [track(A), track(B), track(B), track(C)])
        server.init()
        self.assertTrue(all(r["full"] for r in server.allrows.values()))

    def test_save_keeps_user_edits_and_does_not_replace_existing_times(self):
        server._sync(False)
        server.edit({"action": "edit", "ids": [A], "note": "听写期间编辑"})
        server._save_audio(A, [SPEECH], "")
        before = server.DB.read_bytes()
        server._save_audio(A, [CAPTION], "不能覆盖")
        self.assertEqual(server.DB.read_bytes(), before)
        server.init()
        self.assertEqual(server.shelf["state"]["by"][A]["note"], "听写期间编辑")
        self.assertEqual(server.allrows[A]["times"], [SPEECH])
        self.assertEqual(server.allrows[A]["chapters"], [CHAPTER])

    def test_pause_does_not_retry_or_leak_track_address(self):
        self.rows = [row(A), row(B), row(C)]
        self.process.side_effect = [[SPEECH], server.audio_index.Pause(SECRET)]
        label, error = server._sync(True)
        self.assertTrue(error)
        self.assertNotIn(SECRET, label + server.DB.read_text("utf-8"))
        self.assertEqual(self.process.call_count, 2)
        self.assertEqual(server.allrows[A]["times"], [SPEECH])
        self.assertFalse(server.allrows[C]["times"])

    def test_three_failures_stop_batch_and_keep_only_public_status(self):
        self.rows = [row(key) for key in (A, B, C, D)]
        server._sync(False)
        self.process.side_effect = RuntimeError(SECRET)
        label, error = server._listen({key: track(key) for key in (A, B, C, D)})
        self.assertTrue(error)
        self.assertEqual(self.process.call_count, 3)
        self.assertNotIn(SECRET, label + server.DB.read_text("utf-8"))
        self.assertTrue(server.allrows[A]["indexStatus"])
        self.assertFalse(server.allrows[D]["indexStatus"])

    def test_seek_chapter_without_local_movie(self):
        server._sync(False)
        self.assertFalse(server.allrows[A]["local"])
        self.assertTrue(server.allrows[A]["hasText"])
        self.assertFalse(server.allrows[A]["full"])
        result = self.seek_chapter()
        self.assertTrue(result["ok"])
        self.seek.assert_called_once_with(server.DATA, A, 8, 16)
        self.assertEqual(server.player_status["actual"], 8.1)
        self.assertFalse(server.player_status["busy"])
        self.assertFalse(server.player_status["error"])

    def test_seek_failure_reports_manual_time_without_private_error(self):
        server._sync(False)
        self.seek.side_effect = RuntimeError(SECRET)
        self.seek_chapter()
        self.assertFalse(server.player_status["busy"])
        self.assertTrue(server.player_status["error"])
        self.assertIn("00:08", server.player_status["label"])
        self.assertNotIn(SECRET, server.player_status["label"])

    def test_reject_tampered_or_nonvideo_seek(self):
        self.rows += [
            row(B, kind="image", chapters=[CHAPTER]),
            row(C, kind="article", chapters=[CHAPTER]),
            row(D, times=[CAPTION]),
        ]
        server._sync(False)
        for key, start, end in (
            (A, 8, 15),
            (A, 8.5, 10),
            (A, 9, 16),
            (A, "8", 16),
            (B, 8, 16),
            (C, 8, 16),
            (D, 8, 16),
        ):
            with self.subTest(key=key, start=start, end=end):
                with self.assertRaises(ValueError):
                    server.open_original(key, start, end)
        self.seek.assert_not_called()
        self.assertFalse(server.player_status["busy"])
