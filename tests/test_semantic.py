"""Synthetic fixtures only. No account, collection or model download required."""

import importlib.util
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import semantic


def cue(at, text):
    return dict(text=text, start=at, end=at + 1.5)


class Passages(unittest.TestCase):
    def test_timed_and_untimed_content(self):
        rows = list(
            semantic.passages(
                dict(
                    id="A",
                    title="春游",
                    chapters=[cue(0, "取景")],
                    times=[
                        cue(0, "背景的山太暗了"),
                        cue(1.5, "可以把阴影提亮"),
                        cue(40, "再来拍张合影"),
                    ],
                    transcript="无需重复索引",
                )
            )
        )
        self.assertEqual(
            [(p.label, p.start, p.end) for p in rows],
            [
                ("章节", 0, 1.5),
                ("字幕", 0, 3),
                ("字幕", 40, 41.5),
                ("标题", None, None),
            ],
        )
        self.assertIn("提亮", rows[1].text)
        self.assertNotIn("合影", rows[1].text)
        self.assertFalse(any("重复" in p.text for p in rows))

    def test_text_can_never_fabricate_times(self):
        parts = list(
            semantic.passages(
                dict(id="B", transcript="x" * 156 + "记住是橙色的落日" + "z" * 149)
            )
        )
        self.assertTrue(any("记住是橙色的落日" in p.text for p in parts))
        self.assertTrue(all(p.start is None and p.end is None for p in parts))

    def test_adjacent_windows(self):
        times = [cue(t, "拍照选景练习") for t in range(0, 100, 2)]
        chunks = list(semantic.windows(times))
        self.assertEqual(chunks[-1][1], times[-1]["end"])
        self.assertTrue(all(a[1] > b[0] for a, b in zip(chunks, chunks[1:])))
        self.assertTrue(all(b - a <= 18 for a, b, _ in chunks))

    def test_query_and_alias(self):
        self.assertGreater(semantic.overlap("朝阳", {"朝阳"}, "日出朝阳"), 0)
        self.assertEqual(semantic.overlap("雨", set(), "朝阳"), 0)
        self.assertEqual(semantic.alternative("如何选BGM")[2], "背景音乐")
        self.assertIsNone(semantic.alternative("painting"))

    def test_no_model_fallback(self):
        with (
            tempfile.TemporaryDirectory() as folder,
            patch.dict(os.environ, SHIMIAO_DATA=folder),
        ):
            engine = semantic.Engine()
            result = engine.search(Path(folder), [], "怎么选机位", [])
            self.assertEqual(result["state"], "off")
            self.assertEqual(list(Path(folder).iterdir()), [])


@unittest.skipUnless(importlib.util.find_spec("numpy"), "optional search components")
class IndexTests(unittest.TestCase):
    def test_dense_match_filter_first_and_deduplicate(self):
        import numpy as np

        records = [
            semantic.Passage(str(i), "字幕", "开始录音", 0, 1) for i in range(45)
        ]
        records.extend(
            [
                semantic.Passage("A", "标题", "河畔的旅行"),
                semantic.Passage("A", "章节", "改善画面的光线", 0, 6),
                semantic.Passage("B", "正文", "下雨"),
            ]
        )
        matrix = np.asarray([[1.0, 0.0]] * 45 + [[0.6, 0.8], [0.8, 0.6], [0.0, 1.0]])
        index = semantic.Index(records, matrix)
        hits = index.find("逆光如何拍照", {"A", "B"}, np.array([1.0, 0.0]))
        self.assertEqual(len(hits), 1)
        self.assertEqual((hits[0]["id"], hits[0]["start"], hits[0]["end"]), ("A", 0, 6))
        self.assertEqual(
            len(index.find("录音", {str(i) for i in range(45)}, np.array([1.0, 0.0]))),
            30,
        )

    def test_prepare_without_query_and_shutdown(self):
        import numpy as np
        from unittest.mock import Mock

        with tempfile.TemporaryDirectory() as folder:
            engine = semantic.Engine()
            self.addCleanup(engine.close)
            encoder = engine._encoder = Mock()
            encoder.encode.return_value = np.ones((1, semantic.DIM), dtype=np.float32)
            data = Path(folder)
            rows = [dict(id="A", title="山顶日出")]
            self.assertEqual(engine.prepare(data, rows)["state"], "building")
            engine._worker.join(timeout=5)
            self.assertEqual(engine.prepare(data, rows)["state"], "ready")
            encoder.encode.assert_called_once_with(["山顶日出"])
            self.assertEqual(engine.search(data, rows, "日出", ["A"])["state"], "ready")
            engine.close()
            self.assertEqual(engine.prepare(data, rows)["state"], "off")

    def test_incremental_cache_and_library_change(self):
        import numpy as np

        class Fake:
            def __init__(self):
                self.calls = []

            def encode(self, texts):
                self.calls.extend(texts)
                result = np.zeros((len(texts), semantic.DIM), dtype=np.float32)
                result[:, 0] = 1
                return result

        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder)
            engine = semantic.Engine()
            engine._encoder = fake = Fake()
            self.addCleanup(engine.close)
            rows = [
                dict(id="A", title="一年四季", transcript="春天去哪里"),
                dict(id="B", title="一年四季"),
            ]

            def run(items):
                result = engine.search(data, items, "去郊游", ["A"])
                self.assertEqual(result["state"], "building")
                engine._worker.join(timeout=5)
                result = engine.search(data, items, "去郊游", ["A"])
                self.assertEqual(result["state"], "ready")
                self.assertEqual(result["total"], 2)
                return result["hits"][0]["excerpt"]

            self.assertEqual(run(rows), "春天去哪里")
            self.assertEqual(
                run([dict(rows[0], transcript="夏天去哪里")]), "夏天去哪里"
            )
            self.assertEqual(fake.calls.count("一年四季"), 1)
            db = sqlite3.connect(data / "bge-v1.sqlite3")
            try:
                self.assertEqual(
                    db.execute("SELECT count(*) FROM vectors").fetchone()[0], 2
                )
                self.assertEqual(
                    db.execute("SELECT DISTINCT length(k) FROM vectors").fetchall(),
                    [(32,)],
                )
            finally:
                db.close()
            raw = (data / "bge-v1.sqlite3").read_bytes()
            for value in fake.calls:
                self.assertNotIn(value.encode(), raw)
            self.assertNotIn("去郊游", json.dumps(rows, ensure_ascii=False))
