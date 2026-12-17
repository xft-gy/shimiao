"""只使用临时目录及合成文件，匹配过程不解码媒体。"""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import local_sources as sources

A, B = "12345678", "12345679"
ITEMS = {A: {"kind": "video"}, B: {"kind": "video"}}
SRT = "1\n00:00:01,500 --> 00:00:03,000\n测试字幕"
VTT = "WEBVTT\n\n00:01.500 --> 00:03.000\n测试字幕"
CUES = [{"start": 1.5, "end": 3, "text": "测试字幕"}]


class LocalSourceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()

    def put(self, name, body="synthetic"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        return path

    def test_combine_existing_files_by_id(self):
        media = self.put(f"attachments/group/{A}/video.mp4")
        self.put(f"outputs/{A}_练习/meta.json", '{"aweme_id":"12345678"}')
        self.put(
            f"outputs/{A}_练习/transcript.txt", "--- 文案 ---\n说明\n--- 转写 ---\n原话"
        )
        self.put(f"{A}.srt", SRT)
        result = sources.collect(ITEMS, [self.root])
        self.assertEqual(set(result), {A})
        self.assertEqual(result[A].path, media)
        self.assertEqual(result[A].times, CUES)
        self.assertEqual(result[A].transcript, "原话")
        self.assertNotIn(str(self.root), repr(result[A]))
        self.assertEqual(media.read_text("utf-8"), "synthetic")

    def test_flat_and_audio_sources(self):
        mp4 = self.put(f"{A}.mp4")
        self.put(f"{A}.vtt", VTT)
        audio = self.put(f"{B}_标题/audio.m4a")
        self.put(f"{B}_标题/meta.json", '{"id":12345679}')
        self.put(f"{B}_标题/transcript.txt", "纯文字")
        result = sources.collect(ITEMS, [self.root])
        self.assertEqual(result[A].path, mp4)
        self.assertEqual(result[A].times, CUES)
        self.assertEqual(result[B].path, audio)
        self.assertEqual(result[B].transcript, "纯文字")
        self.assertEqual(result[B].times, [])

    def test_reject_invalid_or_conflicting_metadata(self):
        self.put(f"{A}_标题/video.mp4")
        for body in (
            "",
            "{{",
            "[]",
            "{}",
            '{"id":"12345679"}',
            '{"id":"12345678","aweme_id":12345679}',
        ):
            self.put(f"{A}_标题/meta.json", body)
            with self.subTest(body=body):
                self.assertEqual(sources.collect(ITEMS, [self.root]), {})

    def test_skip_unmatched_hidden_wrong_kind_and_malformed(self):
        for name in (
            f".hidden/{A}.mp4",
            f"{A}/{B}.srt",
            "99999999.mp4",
            f"{B}.mp4",
            f"{A}1.mp4",
            f"{A}x/video.mp4",
            f"{A}/other.mp4",
        ):
            self.put(name, SRT)
        self.put(f"{A}.vtt", "无时间")
        self.put(f"{A}/transcript.txt", "--- 文案 ---\n不是文字稿\n--- 转写 ---\n")
        self.put(f"{A}.mp4", "")
        items = {A: ITEMS[A], B: {"kind": "image"}}
        self.assertEqual(sources.collect(items, [self.root / "missing", self.root]), {})

    def test_publication_text_is_not_a_transcript(self):
        self.put(f"{A}/video.txt", "视频说明")
        self.put(f"{A}/transcript.txt", "--- 文案 ---\n只有标题")
        self.assertEqual(sources.collect(ITEMS, [self.root]), {})

    def test_skip_symlinks_including_ancestors_and_metadata(self):
        movie = self.put("source/movie.mp4")
        meta = self.put("source/meta.json", '{"id":"12345679"}')
        self.put(f"source/library/{A}.mp4")
        folder = self.root / "scan"
        self.put(f"scan/{B}/video.mp4")
        try:
            (folder / f"{A}.mp4").symlink_to(movie)
            (folder / B / "meta.json").symlink_to(meta)
            (folder / "alias").symlink_to(movie.parent, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("操作系统不允许创建符号链接")
        for root in (folder, folder / "alias", folder / "alias/library"):
            self.assertEqual(sources.collect(ITEMS, [root]), {})

    def test_directory_priority_and_bad_captions(self):
        movie = self.put(f"first/{A}.mp4")
        self.put(f"first/{A}.vtt", "损坏")
        self.put(f"second/{A}.mp4")
        self.put(f"second/{A}.srt", SRT)
        result = sources.collect(ITEMS, [self.root / "first", self.root / "second"])
        self.assertEqual(result[A].path, movie)
        self.assertEqual(result[A].times, CUES)

    def test_limits_and_cancellation(self):
        self.put(f"group/{A}/video.mp4")
        self.put(f"group/{A}/captions.srt", SRT)
        with patch.multiple(sources, _MAX_MEDIA=1, _MAX_TEXT=1):
            self.assertEqual(sources.collect(ITEMS, [self.root]), {})
        for limits in ({"_MAX_DEPTH": 1}, {"_MAX_ENTRIES": 1}):
            with patch.multiple(sources, **limits):
                self.assertEqual(sources.collect(ITEMS, [self.root]), {})
        with self.assertRaises(InterruptedError):
            sources.collect(ITEMS, [self.root], lambda: True)
