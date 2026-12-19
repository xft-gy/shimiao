"""Exercise a detached server with a synthetic shelf, no model or real profile."""

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock, patch

import install_skill
import server
from skills.shimiao.scripts import search


class StartupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data = self.root / "资料库"
        self.shelf = self.data / "shelf.json"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.target, _ = install_skill.install(
            self.root / "skills", self.port, data=self.data, python=Path(sys.executable)
        )
        self.env = dict(
            os.environ,
            HOME=str(self.root),
            USERPROFILE=str(self.root),
            SHIMIAO_LOCAL_AUTO="1",
        )
        self.env.pop("SHIMIAO_PORT", None)
        self.addCleanup(self.release)

    def release(self):
        with patch.multiple(server, DATA=self.data, PORT=self.port):
            if server.release_skill():
                for _ in range(40):
                    try:
                        search.request(self.port)
                    except OSError:
                        break
                    time.sleep(0.05)

    def client(self, *args):
        result = subprocess.run(
            [sys.executable, "-B", str(self.target / "scripts/search.py"), *args],
            env=self.env,
            cwd=self.root,
            capture_output=True,
            timeout=25,
        )
        self.assertNotIn(b"Traceback", result.stderr)
        return json.loads(result.stdout)

    def test_no_existing_library_never_creates_one(self):
        self.assertIn("资料库", self.client("日落")["error"])
        self.assertFalse(self.data.exists())

    def test_idle_background_exits_without_launching_tasks(self):
        http = MagicMock()
        http.__enter__.return_value = http
        with (
            patch.object(server, "ThreadingHTTPServer", return_value=http),
            patch.object(server, "time") as clock,
            patch.object(server, "schedule_once") as schedule,
            patch.object(server, "launch") as launch,
            patch.object(server.webbrowser, "open") as browser,
            patch.object(server.search_engine, "close") as close,
            patch.object(server.browser_session, "shutdown"),
            patch.dict(os.environ, SHIMIAO_LOCAL_AUTO="1"),
        ):
            clock.monotonic.side_effect = [0, 899, 901]
            server.serve(False, background=True)
            self.assertEqual(http.handle_request.call_count, 2)
            close.assert_called_once()
            for action in [schedule, launch, browser]:
                action.assert_not_called()

    def test_launcher_uses_fixed_program_and_keeps_explicit_media_configuration(self):
        self.data.mkdir()
        self.shelf.write_bytes(b"{}")
        with (
            patch.object(search, "ROOT", self.target),
            patch.dict(
                os.environ,
                SHIMIAO_LOCAL_AUTO="1",
                SHIMIAO_LIBRARY=str(self.root),
                SHIMIAO_MODEL=str(self.root / "model"),
            ),
            patch.object(search.subprocess, "Popen") as popen,
        ):
            search.start_service(self.port, search.launch_config(self.port))
            self.assertEqual(
                popen.call_args.args[0],
                [sys.executable, "-E", "-B", str(server.HERE / "server.py"), "--skill"],
            )
            env = popen.call_args.kwargs["env"]
            self.assertNotIn("SHIMIAO_LOCAL_AUTO", env)
            self.assertEqual(env["SHIMIAO_LIBRARY"], str(self.root))
            self.assertEqual(env["SHIMIAO_MODEL"], str(self.root / "model"))

    def test_same_app_different_library_is_rejected(self):
        with (
            patch.object(search, "ROOT", self.target),
            patch.object(
                search,
                "request",
                return_value={
                    "app": "shimiao-community-v1",
                    "skill": 1,
                    "library": "elsewhere",
                },
            ),
            self.assertRaisesRegex(search.SearchError, "另一套资料库"),
        ):
            search.ensure_service(self.port)

    def test_other_service_is_never_replaced_or_queried(self):
        with (
            patch.object(search, "request", return_value={"app": "other"}) as call,
            patch.object(search, "start_service") as start,
        ):
            with self.assertRaises(search.SearchError):
                search.ensure_service(self.port)
            start.assert_not_called()
            call.assert_called_once_with(self.port)

    def test_concurrent_cold_start_browser_links_reuse_and_manual_handoff(self):
        self.data.mkdir()
        key = "12345678901"
        row = dict(
            id=key,
            title="摄影",
            transcript="",
            kind="video",
            times=[dict(start=1, end=2, text="拍日落")],
        )
        raw = dict(
            version=1,
            synced=[key],
            state=dict(by={}, folders=[]),
            items={key: row},
            auto=dict(enabled=True),
            at="",
            demo=False,
        )
        original = json.dumps(raw).encode()
        self.shelf.write_bytes(original)
        url = f"http://127.0.0.1:{self.port}/#clip/{key}/s/1.0/2.0"
        with ThreadPoolExecutor(max_workers=3) as pool:
            queries = [pool.submit(self.client, "--context", url) for _ in range(3)]
            for query in queries:
                item = query.result()["hits"][0]
                self.assertEqual(item["local_url"], url)
                self.assertEqual(item["excerpt"], "拍日落")
        self.assertTrue(search.request(self.port)["background"])
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        try:
            conn.request(
                "GET",
                "/",
                headers={"Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "cross-site"},
            )
            self.assertIn(b"app.js", conn.getresponse().read())
            conn.request("GET", "/api/job", headers={"X-Shimiao": "1"})
            self.assertEqual(json.loads(conn.getresponse().read())["rev"], 0)
        finally:
            conn.close()
        with (
            patch.object(search, "ROOT", self.target),
            patch.object(search, "start_service") as start,
        ):
            search.ensure_service(self.port)
            start.assert_not_called()
        self.assertEqual(self.shelf.read_bytes(), original)
        with (
            patch.multiple(server, DATA=self.data, PORT=self.port),
            server.data_lock(self.data, handoff=True),
            self.assertRaises(ConnectionRefusedError),
        ):
            search.request(self.port)
