"""Synthetic search regressions; no model download or customer records."""

import importlib.util
import unittest

import relevance
import semantic


class SpokenQueries(unittest.TestCase):
    def test_strip_only_leading_search_requests(self):
        self.assertEqual(relevance.subject("帮我查收藏夹，怎么剪片子"), "怎么剪片子")
        self.assertEqual(
            relevance.subject("我记得有条讲没麦克风怎么录音的视频"),
            "没麦克风怎么录音",
        )
        for text in (
            "没有收藏夹怎么管理",
            "我的收藏夹在哪",
            "查收藏夹",
            "查收藏夹，AI",
        ):
            self.assertEqual(relevance.subject(text), text)

    def test_term_boundaries_and_negatives(self):
        self.assertIsNone(relevance.rewrite("painting 画笔怎么配合"))
        self.assertIsNone(relevance.rewrite("怎么做AI产品的人机交互"))
        self.assertIsNone(relevance.rewrite("AI品牌合作广告"))
        self.assertIn("分配任务", relevance.rewrite("如何让智能体分工"))
        self.assertIn("Agent", relevance.rewrite("几个 AI 一起干活"))
        self.assertNotIn("配音", relevance.rewrite("AI 分工做动画"))
        self.assertFalse(relevance.concepts("给场景配音效"))
        self.assertTrue(relevance.concepts("语音 API"))

    def test_repeated_subtitles_do_not_change_document_frequency(self):
        a = semantic.Passage("a", "字幕", "水彩颜料", 5, 7)
        b = semantic.Passage("b", "标题", "水彩技法")
        once = relevance.Evidence([a, b])
        repeated = relevance.Evidence([a, b, a, a, a])
        self.assertEqual(once.weight, repeated.weight)
        self.assertGreater(repeated.weight["颜料"], repeated.weight["水彩"])


@unittest.skipUnless(importlib.util.find_spec("numpy"), "optional search components")
class LocalRanking(unittest.TestCase):
    def setUp(self):
        import numpy as np

        self.np = np
        self.v = np.array([1.0, 0.0])

    def test_action_beats_generic_prefix_preserving_exact_excerpt(self):
        records = [
            semantic.Passage("a", "字幕", "几个 AI 怎么接品牌合作邀请", 2, 8),
            semantic.Passage(
                "b", "字幕", "Agent 接到需求后分配任务，还要协调进度。", 25.8, 36
            ),
            semantic.Passage("c", "字幕", "几个人一起租房", 0, 3),
        ]
        idx = semantic.Index(
            records, self.np.array([[0.69, 0.52], [0.62, 0.82], [0.47, 0.18]])
        )
        q = "几个 AI 怎么分工合作"
        hits = idx.find(q, {"a", "b", "c"}, self.v, paraphrase=self.np.array([0, 1]))
        self.assertEqual(hits[0]["excerpt"], records[1].text)
        self.assertEqual((hits[0]["start"], hits[0]["end"]), (25.8, 36))
        self.assertEqual(idx.find(q, {"a"}, self.v)[0]["id"], "a")

    def test_spaced_product_name_in_transcript_is_an_anchor(self):
        records = [
            semantic.Passage("a", "字幕", "编辑器中调试工具", 2, 4),
            semantic.Passage("b", "字幕", "在 VSCode 中设置断点", 8, 10),
        ]
        idx = semantic.Index(records, self.np.array([[0.76, 0], [0.71, 0]]))
        for q in ("VS Code 怎么打开调试", "VSCode 怎么打开调试"):
            self.assertEqual(idx.find(q, {"a", "b"}, self.v)[0]["id"], "b")
        self.assertEqual(set(relevance.names("photography")), {"photography"})
        self.assertEqual(set(relevance.names("ai和agent")), set())

    def test_english_alias_does_not_match_inside_another_word(self):
        records = [semantic.Passage("a", "字幕", "painting", 0, 4)]
        idx = semantic.Index(records, self.np.array([[0.25, 0.96]]))
        self.assertEqual(
            idx.find(
                "人工智能",
                {"a"},
                self.v,
                semantic.alternative("人工智能"),
                self.np.array([0, 1]),
            ),
            [],
        )

    def test_timed_only_is_applied_before_deduplication(self):
        records = [
            semantic.Passage("a", "标题", "吉他换弦"),
            semantic.Passage("a", "字幕", "把旧的弦拆下来", 3, 10),
        ]
        idx = semantic.Index(records, self.np.array([[0.99, 0], [0.79, 0]]))
        self.assertEqual(idx.find("吉他换弦", {"a"}, self.v)[0]["label"], "标题")
        self.assertEqual(
            idx.find("吉他换弦", {"a"}, self.v, timed_only=True)[0]["label"], "字幕"
        )

    def test_weak_guesses_not_promoted_to_answers(self):
        records = [semantic.Passage("a", "字幕", "修理缝纫机", 30, 39)]
        idx = semantic.Index(records, self.np.array([[0.49, 0]]))
        self.assertEqual(idx.find("西班牙旅行", {"a"}, self.v), [])
        self.assertEqual(idx.find("修理缝纫机", {"a"}, self.v)[0]["id"], "a")
        other = semantic.Index(records, self.np.array([[0.63, 0]]))
        self.assertEqual(other.find("ABC123", {"a"}, self.v), [])
