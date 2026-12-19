"""Synthetic, offline tests for the minimal read-only skill protocol."""

import json
import threading
import unittest
from unittest.mock import patch

import agent_search
import server
from skills.shimiao.scripts import search as client


A, B, C = "10000000001", "10000000002", "10000000003"


def cue(t, text):
    return dict(start=t, end=t + 1, text=text)


def library():
    return [
        dict(
            id=A,
            kind="video",
            author="小拾",
            title="私人标题",
            times=[
                cue(4, "准备"),
                cue(5, "手机对准天空"),
                cue(6, "降低曝光"),
                cue(7, "收尾"),
            ],
            chapters=[cue(0, "日落")],
        ),
        dict(id=B, kind="article", author="小乙", times=[], chapters=[]),
        dict(id=C, kind="video", author="小拾", times=[], chapters=[]),
        dict(id="0", kind="video", demo=True),
    ]


def matches(query, ids):
    return dict(
        state="ready",
        hits=[
            dict(
                id=A, label="字幕", start=4, end=8, excerpt="日落时如何曝光", score=0.69
            ),
            dict(id=B, label="正文", start=None, end=None, excerpt="晚霞"),
            dict(id=C, label="标题", start=None, end=None, excerpt="归档作品"),
        ],
    )


class SkillAPI(unittest.TestCase):
    def setUp(self):
        self.rows = library()
        self.meta = {C: dict(archive=True), A: dict(note="私密备注")}
        self.req = dict(mode="search", q="拍夕阳")

    def call(self, req, find=matches):
        return agent_search.handle(req, self.rows, self.meta, find)

    def test_filtering_before_limit_and_privacy(self):
        def search(q, ids):
            self.assertEqual(ids, {A})
            return matches(q, ids)

        result = self.call(dict(self.req, author="@小拾", kind="timed"), search)
        self.assertEqual(len(result["hits"]), 1)
        raw = json.dumps(result, ensure_ascii=False)
        for hidden in ["小拾", "私人标题", "私密备注", "归档作品", "score"]:
            self.assertNotIn(hidden, raw)
        self.assertEqual(result["hits"][0]["fragment"], f"#clip/{A}/s/4/8")

    def test_pagination_and_untimed(self):
        self.assertTrue(self.call(dict(self.req, limit=1))["more"])
        last = self.call(dict(self.req, offset=1))
        self.assertFalse(last["more"])
        (hit,) = last["hits"]
        self.assertIsNone(hit["start"])
        self.assertEqual(hit["fragment"], f"#clip/{B}")
        self.assertEqual(hit["rank"], 2)

    def test_context_has_real_boundaries(self):
        req = dict(mode="context", id=A, source="字幕", start=5, end=6)
        (hit,) = self.call(req)["hits"]
        self.assertEqual(hit["before"][0]["text"], "准备")
        self.assertEqual(hit["after"][0]["text"], "降低曝光")
        full = self.call(dict(req, start=4, end=8))["hits"][0]
        self.assertIn("手机对准天空", full["excerpt"])
        chapter = self.call(dict(req, source="章节", start=0, end=1))["hits"][0]
        self.assertEqual(chapter["fragment"], f"#clip/{A}/c/0/1")
        self.assertNotIn("before", chapter)
        for changes in [
            dict(id=C),
            dict(end=6.1),
            dict(source="标题"),
            dict(start=True),
            dict(start=0, end=1),
        ]:
            with self.assertRaises(ValueError):
                self.call(dict(req, **changes))

    def test_request_bounds(self):
        for changes in [
            dict(mode="import"),
            dict(limit=0),
            dict(offset=30),
            dict(q=" "),
            dict(limit=True),
            dict(q="x" * 121),
        ]:
            with self.assertRaises(ValueError):
                self.call(dict(self.req, **changes))
        self.assertEqual(
            self.call(self.req, lambda q, ids: dict(state="off"))["state"], "off"
        )

    def test_context_only_accepts_urls_from_the_configured_service(self):
        base = "http://127.0.0.1:18357/"
        for link in [
            "https://example.com/",
            "#clip/10000000001",
            base + "#clip/10000000001/s/5/6?open=1",
            base.replace("357", "359") + "#clip/10000000001/s/5/6",
        ]:
            with self.assertRaises(client.SearchError):
                client.context_payload(link, base)

    def test_round_trip_on_temporary_loopback_server(self):
        with server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
            host, port = http.server_address
            root = f"http://{host}:{port}/"
            t = threading.Thread(target=http.serve_forever, daemon=True)
            t.start()
            try:
                with (
                    patch.multiple(
                        server,
                        HOST=f"{host}:{port}",
                        URL=root[:-1],
                        view={"items": self.rows},
                        shelf={"state": {"by": self.meta}},
                    ),
                    patch.object(
                        server.search_engine,
                        "search",
                        side_effect=lambda d, r, q, ids, *, timed_only: matches(q, ids),
                    ) as lookup,
                ):
                    args = type(
                        "Options",
                        (),
                        dict(
                            query="怎样拍日落",
                            kind="all",
                            offset=0,
                            limit=2,
                            author="",
                            context=None,
                        ),
                    )()
                    hit = client.query(port, args)["hits"][0]
                    self.assertEqual(hit["local_url"], root + f"#clip/{A}/s/4/8")
                    self.assertFalse(lookup.call_args.kwargs["timed_only"])
                    args.kind = "timed"
                    self.assertEqual(
                        client.query(port, args)["hits"][0]["source"], "字幕"
                    )
                    self.assertTrue(lookup.call_args.kwargs["timed_only"])
                    args.context = root + f"#clip/{A}/s/5/6"
                    ctx = client.query(port, args)["hits"][0]
                    self.assertEqual(
                        ctx["before"][0]["local_url"], root + f"#clip/{A}/s/4/5"
                    )
                    conn = client.http.client.HTTPConnection(host, port, timeout=5)
                    conn.request("POST", "/api/skill", b"{}")
                    self.assertEqual(conn.getresponse().status, 403)
                    conn.close()
            finally:
                http.shutdown()
                t.join()
