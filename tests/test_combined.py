"""Offline tests. Test media is synthetic and all HTTP input is mocked."""

import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audio_index as audio
import timing


URL = "https://example.douyinvod.com/"
FF = os.getenv("FFMPEG") or shutil.which("ffmpeg")


def rendition(name="small", size=100):
    return dict(format="mp4", play_addr=dict(data_size=size, url_list=[URL + name]))


def work():
    return dict(
        video_control=dict(allow_download=True),
        video=dict(bit_rate=[rendition("big", 200), rendition()]),
    )


class CombinedTests(unittest.TestCase):
    def test_explicit_opt_in_and_order(self):
        d = work()

        def select():
            return audio.select(d, 20, combined=True)[0]

        self.assertIsNone(audio.select(d, 20)[0])
        self.assertIsNone(audio.select(d, 20, combined=1)[0])
        self.assertTrue(select().combined)
        self.assertEqual(select().url, URL + "small")
        d["video"].update(rendition("original", 90))
        self.assertEqual(select().url, URL + "original")
        d["video"]["download_addr"] = rendition("download", 250)["play_addr"]
        self.assertEqual(select().url, URL + "download")
        meta = dict(size=500, url_list=dict(main_url=URL + "speech"))
        d["video"]["bit_rate_audio"] = [dict(audio_meta=meta)]
        self.assertEqual(select().url, URL + "speech")
        self.assertFalse(select().combined)

    def test_empty_platform_payment_metadata(self):
        data = work()
        paid = data["entertainment_video_paid_way"] = {
            "enable_use_new_ent_data": False,
            "paid_type": 0,
            "paid_ways": [],
        }
        series = data["series_paid_info"] = {"item_price": 0, "series_paid_status": 0}

        def select():
            return audio.select(data, 3, combined=True)[0]

        self.assertIsNotNone(select())
        for record, values in (
            (
                paid,
                {
                    "enable_use_new_ent_data": True,
                    "paid_type": 1,
                    "paid_ways": [1],
                    "unknown": 1,
                },
            ),
            (series, {"item_price": 1, "series_paid_status": 1, "unknown": 1}),
        ):
            for key, value in values.items():
                with patch.dict(record, {key: value}):
                    self.assertIsNone(select(), key)
        self.assertIsNotNone(select())

    def test_refuse_restrictions(self):
        for field in (
            "is_private",
            "is_prohibited",
            "private_status",
            "is_pay",
            "is_paid",
            "prevent_download_type",
            "isEncrypted",
            "is_drm",
            "drm",
            "pay_info",
            "is_paid_video",
        ):
            d = work()
            d["video"]["bit_rate"][1]["play_addr"][field] = 1
            self.assertIsNone(audio.select(d, 20, combined=True)[0], field)
        for v in (None, False, 1):
            d = work()
            d["video_control"]["allow_download"] = v
            self.assertIsNone(audio.select(d, 20, combined=True)[0])
        for size in (0, -1, True, 1.1, 256 * 1024**2 + 1):
            d = work()
            d["video"]["bit_rate"] = [rendition(size=size)]
            self.assertIsNone(audio.select(d, 20, combined=True)[0])
        for value in (None, "m3u8", ""):
            d = work()
            d["video"]["bit_rate"] = [dict(rendition(), format=value)]
            self.assertIsNone(audio.select(d, 20, combined=True)[0])
        d = work()
        self.assertIsNone(audio.select(d, 3600.1, combined=True)[0])
        d["video"]["bit_rate"] = [
            dict(
                format="mp4",
                play_addr=dict(data_size=11, url_list=["https://localhost/a"]),
            )
        ]
        self.assertIsNone(audio.select(d, 20, combined=True)[0])

    def test_cancel_and_cleanup(self):
        track = audio.select(work(), 20, combined=True)[0]

        def decode(path, progress, **kw):
            self.assertTrue(kw["combined"])
            self.assertFalse(kw["audio_only"])
            self.assertEqual(kw["expected_duration"], 20)
            self.assertTrue(path.exists())
            raise InterruptedError

        response = io.BytesIO(b"0000ftyp" + bytes(92))
        response.status = 200
        response.headers = {"Content-Length": "100"}
        with (
            patch.object(audio, "build_opener") as net,
            patch.object(timing, "transcribe", side_effect=decode) as asr,
        ):
            net.return_value.open.return_value = response
            with self.assertRaises(InterruptedError):
                audio.process(track, lambda n: None, lambda: False)
            self.assertFalse(asr.call_args.args[0].parent.exists())

    @unittest.skipUnless(
        FF and importlib.util.find_spec("av") and importlib.util.find_spec("numpy"),
        "needs FFmpeg, PyAV and numpy",
    )
    def test_delayed_synthetic_speech(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "test.mp4"
            subprocess.run(
                [
                    FF,
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "color=black:s=64x64:r=5:d=3",
                    "-itsoffset",
                    "0.5",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=480:duration=2",
                    "-c:v",
                    "mpeg4",
                    "-c:a",
                    "aac",
                    str(path),
                ],
                check=True,
            )
            samples, offset, duration = timing._audio(path, "combined", 3)
            self.assertAlmostEqual(offset, 0.5, delta=0.05)
            self.assertAlmostEqual(samples.size / 16000, 2, delta=0.08)
            self.assertAlmostEqual(duration, 2.5, delta=0.08)
            with self.assertRaises(ValueError):
                timing._audio(path, "audio", 3)
            with self.assertRaises(ValueError):
                timing._audio(path, "combined", 1)
