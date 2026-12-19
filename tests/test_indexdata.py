"""仅用合成响应验证网页索引和本地清单兼容性。"""

import json
import unittest

import catalog


KEY = "12345678"
CUE = {"start": 1, "end": 3, "text": "第一句"}
LINK = "https://media.invalid/video?token=private"


def empty():
    return {"items": {}, "state": {"folders": [], "by": {}}}


def add(shelf, online=False, **fields):
    row = catalog.normalize({"id": KEY, **fields})
    catalog.merge(shelf, {KEY: (row, {})}, online=online)
    return shelf["items"][KEY]


class WebTextTests(unittest.TestCase):
    def test_sorted_chapters_and_fallback(self):
        raw = {
            "chapter_list": [
                {"timestamp": 4750, "desc": "正片", "detail": "演示", "url": LINK},
                {"timestamp": 0, "desc": "开始", "detail": "开始"},
                {"timestamp": 9500, "desc": "已结束"},
            ],
            "recommend_chapter_info": {
                "recommend_chapter_list": [
                    {"timestamp": "4750", "desc": "重复"},
                    {"timestamp": 1500, "detail": "准备"},
                ]
            },
        }
        self.assertEqual(
            catalog.web_text(raw, 9),
            {
                "chapters": [
                    {"start": 0, "end": 1.5, "text": "开始"},
                    {"start": 1.5, "end": 4.75, "text": "准备"},
                    {"start": 4.75, "end": 9, "text": "正片 · 演示"},
                ]
            },
        )
        raw.pop("chapter_list")
        result = catalog.web_text(raw, 0)["chapters"]
        self.assertEqual(result[-1]["end"], 19.75)

    def test_ignore_untimed_copy_and_external_tracks(self):
        raw = {
            "caption": "WEBVTT\n\n00:00.000 --> 00:01.000\n不能作字幕",
            "desc": "这是作品介绍",
            "video": {"subtitle_infos": [{"url": LINK, "content": LINK}]},
            "chapter_list": [{"timestamp": 0, "desc": LINK}],
        }
        self.assertEqual(catalog.web_text(raw, 10), {})

    def test_cues_are_timed_and_track_is_not_mixed(self):
        tracks = [
            {"url": LINK},
            {
                "cues": [
                    {"start_ms": 3250, "end_ms": 5500, "text": "第二句"},
                    dict(CUE, url=LINK),
                    {"text": "无起点", "end": 3},
                ]
            },
            {"cues": [dict(CUE, text="别的语言")]},
        ]
        data = catalog.web_text({"video": {"subtitle_infos": tracks}}, 5)
        self.assertEqual(
            data,
            {
                "times": [CUE, {"start": 3.25, "end": 5, "text": "第二句"}],
                "indexSource": "captions",
            },
        )

    def test_inline_vtt(self):
        vtt = "WEBVTT\n\n00:01.000 --> 00:03.000\n<b>第一句</b>"
        data = catalog.web_text(
            {"video": {"subtitle_infos": [{"vtt": vtt, "url": LINK}]}}, 4
        )
        self.assertEqual(data, {"times": [CUE], "indexSource": "captions"})

    def test_read_only_inline_srt_when_no_media_is_allowed(self):
        sub = "1\r00:00:01,000 --> 00:00:03,000\r第一句\r"
        for entry in (
            {"video": {"subtitle_srt": sub}},
            {"subtitle_infos": [{"srt": sub, "url": LINK}]},
        ):
            raw = dict(entry, video_control={"allow_download": False})
            self.assertEqual(
                catalog.web_text(raw, 4), {"times": [CUE], "indexSource": "captions"}
            )
        self.assertEqual(catalog.web_text({"desc": sub, "caption": sub}, 4), {})

    def test_comments_and_out_of_bounds_are_not_cues(self):
        doc = (
            "WEBVTT\r\rNOTE comment\r00:00.000 --> 00:01.000\rnot a cue\r\r"
            "999999999:00:01.000 --> 00:03.000\rwrong\r\r"
            "1\r00:01.000 --> 00:03.000 align:start\r第一句"
        )
        self.assertEqual(catalog.parse_sub(doc.encode()), [CUE])
        self.assertEqual(catalog.web_text({"subtitle_vtt": doc}, 5)["times"], [CUE])

    def test_invalid_data_does_not_create_zero_second_cues(self):
        bad = [None, {}, True, "NaN", -1, float("inf")]
        raw = {
            "chapter_list": [{"timestamp": t, "desc": "错"} for t in bad],
            "video": {
                "subtitle_infos": [
                    None,
                    {"vtt": "WEBVTT\n-->"},
                    {"cues": [dict(CUE, start=t) for t in bad]},
                ]
            },
        }
        self.assertEqual(catalog.web_text(raw, 3), {})


class BackupTests(unittest.TestCase):
    def test_old_shelf_export_only_keeps_portable_fields(self):
        shelf = empty()
        shelf["items"][KEY] = {
            "id": KEY,
            "kind": "video",
            "times": [dict(CUE, url=LINK)],
            "play_addr": LINK,
        }
        exported = catalog.export(shelf)
        self.assertNotIn("private", json.dumps(exported))
        item = exported["items"][0]
        self.assertEqual(item["times"], [CUE])
        self.assertEqual((item["chapters"], item["indexSource"]), ([], ""))

    def test_round_trip(self):
        shelf = empty()
        add(
            shelf,
            times=[dict(CUE, url=LINK)],
            chapters=[dict(CUE, play_addr=LINK)],
            indexSource="audio",
            indexStatus="已生成",
            video={"url": LINK},
        )
        saved = json.dumps(catalog.export(shelf), allow_nan=False)
        self.assertNotIn("private", saved)
        restored = empty()
        catalog.merge(restored, *catalog.unpack(saved))
        self.assertEqual(shelf, restored)

    def test_keep_local_times_and_annotations(self):
        for source in ("audio", None):
            shelf = empty()
            row = add(shelf, times=[CUE], indexSource=source, indexStatus="本地字幕")
            if source is None:
                for key in ("indexSource", "indexStatus", "chapters"):
                    row.pop(key)
            shelf["state"]["by"][KEY] = {"note": "本地注释"}
            row = add(
                shelf,
                online=True,
                chapters=[CUE],
                times=[dict(CUE, text="网络字幕")],
                indexSource="captions",
            )
            self.assertEqual(row["times"], [CUE])
            self.assertEqual(row["indexSource"], source or "")
            self.assertEqual(row["indexStatus"], "本地字幕" if source else "")
            self.assertEqual(row["chapters"], [CUE])
            self.assertEqual(shelf["state"]["by"][KEY]["note"], "本地注释")

    def test_empty_sync_does_not_erase_old_data(self):
        shelf = empty()
        add(shelf, chapters=[CUE], indexStatus="待转写")
        row = add(shelf, online=True)
        self.assertEqual(row["chapters"], [CUE])
        self.assertEqual(row["indexStatus"], "待转写")
        row = add(shelf, online=True, times=[CUE], indexSource="captions")
        self.assertEqual(row["indexSource"], "captions")
        self.assertEqual(row["indexStatus"], "")

    def test_duplicate_rows_keep_source_with_cues(self):
        data = [
            {"id": KEY, "times": [CUE], "indexSource": "audio"},
            {"id": KEY, "chapters": [CUE]},
        ]
        result, _ = catalog.unpack(json.dumps(data))
        self.assertEqual(result[KEY][0]["indexSource"], "audio")
        data.append({"id": KEY, "times": [dict(CUE, text="手动字幕")]})
        result, _ = catalog.unpack(json.dumps(data))
        self.assertEqual(result[KEY][0]["indexSource"], "")

    def test_reject_unknown_source(self):
        record = add(empty(), times=[CUE], indexSource="invalid", indexStatus=LINK)
        self.assertEqual((record["indexSource"], record["indexStatus"]), ("", ""))
