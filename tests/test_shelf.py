"""No network or access to a real collection."""

import json
import os
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import patch

import catalog
import server

KEY = "1111111111111111111"


class ShelfTests(unittest.TestCase):
    def setUp(self):
        self.sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(self.sandbox.cleanup)
        data = Path(self.sandbox.name)
        m = patch.multiple(server, DATA=data, DB=data / "shelf.json")
        m.start()
        self.addCleanup(m.stop)
        before = os.umask(0o077)
        self.addCleanup(os.umask, before)
        server.init()

    def test_blank_and_demo(self):
        self.assertEqual(server.view["items"], [])
        server.edit({"action": "demo"})
        server.edit({"action": "demo"})
        (example,) = server.view["items"]
        self.assertEqual(example["url"], "")
        self.assertTrue(example["local"])
        self.assertAlmostEqual(example["duration"], 24, places=1)
        (time,) = [r for r in example["times"] if "批量改字幕" in r["text"]]
        self.assertEqual((time["start"], time["end"]), (8, 16))
        self.assertEqual(catalog.export(server.shelf)["items"], [])

    def add(self, text):
        return server.edit(dict(action="import", text=text))

    def test_csv_and_merge(self):
        self.add("id,title,author\n" + KEY + ",测试教学,小拾")
        self.add("https://www.douyin.com/video/" + KEY + "?tracking=discard")
        self.assertEqual(len(server.allrows), 1)
        self.assertFalse(server.allrows[KEY]["local"])
        self.assertEqual(server.allrows[KEY]["title"], "测试教学")
        self.assertNotIn("discard", server.DB.read_text("utf8"))

    def test_all_or_nothing(self):
        self.add(json.dumps([dict(id=KEY)]))
        before = server.DB.read_bytes()
        with self.assertRaises(ValueError):
            self.add("id,title\n2222222222222222222,新条目\ninvalid,坏格式")
        self.assertEqual(server.DB.read_bytes(), before)
        with self.assertRaises(ValueError):
            self.add(
                '[{"id":"'
                + KEY
                + '","url":"https://www.douyin.com/note/2222222222222222222"}]'
            )

    def test_moving_folders_and_restore(self):
        self.add(
            json.dumps(
                [
                    dict(
                        id=KEY,
                        title="示例",
                        path="/not-imported.mp4",
                        times=[dict(start=2, end=4, text="时光")],
                    )
                ]
            )
        )
        self.assertNotIn("path", server.allrows[KEY])
        self.assertFalse(server.allrows[KEY]["local"])
        server.edit(dict(action="new", value="剪辑"))
        server.edit(
            dict(action="edit", value="剪辑", tags="a,b", note="自己写的", ids=[KEY])
        )
        server.edit(dict(action="rename", old="剪辑", value="剪辑课"))
        server.edit(dict(action="archive", ids=[KEY], on=True))
        export = catalog.export(server.shelf)
        items, folders = catalog.unpack(json.dumps(export))
        empty = {"items": {}, "state": {"folders": [], "by": {}}}
        catalog.merge(empty, items, folders)
        self.assertEqual(empty["items"][KEY]["times"][0]["start"], 2)
        self.assertEqual(empty["state"]["folders"], ["剪辑课"])
        self.assertEqual(
            empty["state"]["by"][KEY],
            catalog.label_data(server.shelf["state"]["by"][KEY]),
        )
        server.edit(dict(action="remove", old="剪辑课"))
        self.assertEqual(server.shelf["state"]["by"][KEY]["folder"], "")
        self.assertIn(KEY, server.allrows)

    def test_note_and_empty_backup(self):
        self.add("https://www.douyin.com/note/" + KEY)
        self.add("id,title\n" + KEY + ",内容")
        self.assertEqual(server.allrows[KEY]["kind"], "image")
        self.add(json.dumps(dict(format="shimiao-1", folders=["空文件夹"], items=[])))
        self.assertIn("空文件夹", server.shelf["state"]["folders"])

    def test_later_link_can_supply_type(self):
        self.add("id,title\n" + KEY + ",内容")
        self.add("https://www.douyin.com/note/" + KEY)
        self.assertEqual(server.allrows[KEY]["kind"], "image")
        self.assertEqual(server.allrows[KEY]["title"], "内容")
        self.assertIn("/note/", server.allrows[KEY]["url"])

    def test_duplicates_in_one_list(self):
        self.add(
            json.dumps(
                [
                    dict(id=KEY, title="指南", kind="article"),
                    dict(id=KEY, author="小拾"),
                ]
            )
        )
        row = server.allrows[KEY]
        self.assertEqual(
            (row["title"], row["author"], row["kind"]), ("指南", "小拾", "article")
        )

    def test_online_bookmark_without_mp4(self):
        self.add(
            json.dumps([dict(id=KEY, chapters=[dict(start=6, end=12.5, text="示例")])])
        )
        self.assertFalse(server.allrows[KEY]["local"])
        server.edit(dict(action="mark", ids=[KEY], start=7, end=11, name="记住这一步"))
        mark = server.shelf["state"]["by"][KEY]["marks"][0]
        self.assertEqual(mark["start"], 7)
        with self.assertRaises(ValueError):
            server.edit(dict(action="mark", ids=[KEY], start=1, end=120, name="超长"))
        server.edit(dict(action="unmark", ids=[KEY], mark=mark["id"]))
        self.assertEqual(server.shelf["state"]["by"][KEY]["marks"], [])

    def test_subtitles(self):
        lines = catalog.parse_sub(
            "WEBVTT\n\n00:01.500 --> 00:04.000\n识别字幕".encode()
        )
        self.assertEqual(lines, [dict(start=1.5, end=4, text="识别字幕")])
        with self.assertRaises(ValueError):
            catalog.parse_sub(b"not timed")

    def test_seek_checks_groups_against_actual_subtitles(self):
        times = [
            dict(text="第一步", start=1, end=2),
            dict(text="第二步", start=2, end=3),
            dict(text="另一段", start=26, end=27),
        ]
        self.add(json.dumps([dict(id=KEY, times=times)]))
        with self.assertRaises(ValueError):
            server.open_original(KEY, 1, 27)
        with self.assertRaises(ValueError):
            server.open_original(KEY, 1, 2.5)
        with (
            patch.object(server, "player_status", {"busy": False, "rev": 0}),
            patch.object(server.threading, "Thread") as thread,
        ):
            server.open_original(KEY, 1, 3)
            thread.return_value.start.assert_called_once()

    def test_local_http(self):
        with server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
            thread = threading.Thread(target=http.serve_forever, daemon=True)
            thread.start()
            host, port = http.server_address

            def call(method, path, body=None, headers=None):
                httpcon = HTTPConnection(host, port, timeout=4)
                httpcon.request(
                    method,
                    path,
                    body,
                    headers={"Host": server.HOST, "X-Shimiao": "1", **(headers or {})},
                )
                response = httpcon.getresponse()
                data = response.read()
                httpcon.close()
                return response.status, data

            try:
                self.add(json.dumps([dict(id=KEY, title="未命名")]))
                self.assertEqual(
                    call("GET", "/api/list", headers={"Origin": "https://example.org"})[
                        0
                    ],
                    403,
                )
                body = json.dumps(dict(q="出门散步", ids=[KEY]))
                self.assertEqual(
                    call("POST", "/api/semantic", body, {"X-Shimiao": ""})[0], 403
                )
                for invalid in (
                    dict(q="", ids=[]),
                    dict(q="x" * 121, ids=[]),
                    dict(q="hello", ids=["unknown"]),
                ):
                    self.assertEqual(
                        call("POST", "/api/semantic", json.dumps(invalid))[0], 400
                    )
                with patch.object(
                    server.search_engine,
                    "search",
                    return_value={"state": "off", "hits": []},
                ) as search:
                    status, payload = call("POST", "/api/semantic", body)
                    self.assertEqual(status, 200)
                    self.assertEqual(json.loads(payload)["state"], "off")
                    search.assert_called_once_with(
                        server.DATA, server.view["items"], "出门散步", [KEY]
                    )
                clip = (server.HERE / "demo/clip.mp4").read_bytes()
                srt = (server.HERE / "demo/captions.srt").read_bytes()
                for kind, file in [("movie", clip), ("sub", srt)]:
                    self.assertEqual(
                        call("POST", "/api/attach/" + kind + "/" + KEY, file)[0], 200
                    )
                self.assertEqual(
                    call("GET", "/video/" + KEY, headers={"Range": "bytes=0-15"}),
                    (206, clip[:16]),
                )
                server.edit(
                    dict(action="mark", name="练习", start=8, end=16, ids=[KEY])
                )
                server.init()
                self.assertEqual(
                    server.shelf["state"]["by"][KEY]["marks"][0]["name"], "练习"
                )
                archive = json.loads(call("GET", "/api/export")[1])
                self.assertNotIn("path", archive["items"][0])
                self.assertEqual(archive["items"][0]["meta"]["marks"][0]["end"], 16)
            finally:
                http.shutdown()
                thread.join()
