"""Offline transport tests. All URLs are fictitious and no network calls are made."""

from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import audio_index as audio
import douyin


URL = "https://example.douyinvod.com/sample?x=do-not-persist"
PAYLOAD = b"0000ftyp" + bytes(32)


def raw(url=URL, allowed=True, size=len(PAYLOAD)):
    meta = {"size": size, "url_list": {"main_url": url}}
    return {
        "aweme_id": "11111111",
        "desc": "测试课",
        "duration": 15000,
        "video_control": {"allow_download": allowed},
        "video": {"bit_rate_audio": [{"audio_meta": meta}]},
    }


def response(payload=PAYLOAD):
    reply = io.BytesIO(payload)
    reply.status = 200
    reply.headers = {}
    return reply


class AudioTests(unittest.TestCase):
    def setUp(self):
        self.track = audio.select(raw(), 15)[0]
        patcher = patch.object(audio, "build_opener")
        self.open = patcher.start().return_value.open
        self.addCleanup(patcher.stop)
        self.open.return_value = response()

    def test_do_not_persist_addresses(self):
        tracks = {}
        col = douyin._Collection(tracks)
        col.add(dict(status_code=0, has_more=0, aweme_list=[raw()]), "0")
        self.assertEqual(tracks["11111111"], self.track)
        self.assertNotIn("do-not-persist", repr(self.track))
        self.assertNotIn("do-not-persist", json.dumps(col.items))
        self.open.assert_not_called()

    def test_rules(self):
        for url in (
            "http://example.douyinvod.com/x",
            "https://notdouyinvod.com/x",
            "https://example.douyinvod.com@localhost/x",
            "https://example.douyinvod.com.evil.test/x",
            "https://example.douyinvod.com:443/x",
            "https://localhost/",
        ):
            self.assertIsNone(audio.select(raw(url), 15)[0])
        for candidate in (
            raw(allowed=False),
            raw(allowed=1),
            raw(size=audio.MAX_BYTES + 1),
            raw(size=0),
            {**raw(), "video_control": {}},
            {**raw(), "is_private": True},
        ):
            self.assertIsNone(audio.select(candidate, 15)[0])
        self.assertIsNone(audio.select(raw(), 3601)[0])
        self.open.assert_not_called()

    def test_transcribe_and_clean_up(self):
        result = [dict(start=1.1, end=3.6, text="示范")]
        with patch.object(
            audio.timing, "transcribe", return_value=result
        ) as transcribe:
            got = audio.process(self.track, lambda v: None, lambda: False)
        self.assertEqual(got, result)
        self.assertTrue(transcribe.call_args.kwargs["audio_only"])
        self.assertFalse(transcribe.call_args.args[0].exists())
        self.assertFalse(self.open.call_args.args[0].has_header("Cookie"))

    def test_fail_and_clean_up(self):
        with patch.object(audio.timing, "transcribe", side_effect=RuntimeError) as asr:
            with self.assertRaises(RuntimeError):
                audio.process(self.track, lambda v: None, lambda: False)
        self.assertFalse(asr.call_args.args[0].parent.exists())

    def test_cancellation(self):
        with self.assertRaises(InterruptedError):
            audio.process(self.track, lambda v: None, lambda: True)
        self.open.assert_not_called()

    def test_no_redirect_no_retry(self):
        self.assertIsNone(audio.NoRedirect().redirect_request())
        for status, expected in (
            (302, audio.Skip),
            (403, audio.Pause),
            (429, audio.Pause),
        ):
            self.open.reset_mock()
            self.open.side_effect = HTTPError(URL, status, "denied", {}, io.BytesIO())
            with self.assertRaises(expected):
                audio.process(self.track, lambda v: None, lambda: False)
            self.assertEqual(self.open.call_count, 1)

    def test_wrong_type_or_size(self):
        with patch.object(audio.timing, "transcribe") as asr:
            for payload in (b"X" * len(PAYLOAD), PAYLOAD[:-1], PAYLOAD + b"X", b""):
                self.open.return_value = response(payload)
                with self.assertRaises(audio.Skip):
                    audio.process(self.track, lambda v: None, lambda: False)
            asr.assert_not_called()
