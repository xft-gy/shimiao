"""Synthetic screen text only, no camera, downloaded media or native OCR needed."""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

import agent_search
import catalog
import screen_text
import semantic

CUE = {"start": 1.5, "end": 3, "text": "测试卡片"}
KEY = "12345678"


class ScreenTest(unittest.TestCase):
    def test_group_by_visible_text_and_time(self):
        lines = [
            {"text": "测试卡片", "h": 0.04},
            {"text": "测试卡片", "h": 0.05},
            {"text": "页脚", "h": 0.01},
            {"text": "22", "h": 0.04},
        ]
        self.assertEqual(
            screen_text.group(
                [(0, 1, []), (1.5, 2, lines), (2, 3, lines), (7, 8, lines)], 4
            ),
            [CUE],
        )
        self.assertEqual(len(screen_text.group([(0, 1, lines), (5, 6, lines)], 6)), 2)
        with patch.dict(os.environ, SHIMIAO_SCREEN_TEXT="0"):
            self.assertFalse(screen_text.enabled())
        with patch.object(screen_text, "enabled", return_value=True):
            self.assertEqual(screen_text.scan(Path("missing.mp4"), 61), [])

    def test_text_remains_distinct_through_backup_and_lookup(self):
        row = catalog.normalize(dict(id=KEY, kind="video", duration=4, screen=[CUE]))
        db = dict(items={KEY: row}, state=dict(folders=[], by={}))
        items, folders = catalog.unpack(json.dumps(catalog.export(db)))
        recovered = items[KEY][0]
        self.assertEqual(recovered["screen"], [CUE])
        self.assertFalse(recovered["times"])
        self.assertEqual([p.label for p in semantic.passages(recovered)], ["画面文字"])
        req = dict(id=KEY, source="画面文字", start=1.5, end=3)
        hit = agent_search.context([recovered], req)["hits"][0]
        self.assertIn("/v/1.5/", hit["fragment"])
        for changed in ({"source": "字幕"}, {"start": 0}, {"end": 3.1}):
            with self.assertRaises(ValueError):
                agent_search.context([recovered], {**req, **changed})
