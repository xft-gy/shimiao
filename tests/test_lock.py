"""跨进程验证数据目录锁。仅使用临时目录中的合成清单。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import server


class DataLockTests(unittest.TestCase):
    def test_service_and_restore_share_the_lock(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "a"
            backup = root / "backup.json"
            backup.write_text('[{"id":"12345678"}]', encoding="utf-8")

            def run(directory, *args):
                return subprocess.run(
                    [sys.executable, "-B", str(server.HERE / "server.py"), *args],
                    env=dict(
                        os.environ,
                        SHIMIAO_DATA=str(directory),
                        SHIMIAO_PORT="0",
                        PYTHONIOENCODING="utf-8",
                    ),
                    capture_output=True,
                    encoding="utf-8",
                    timeout=10,
                )

            with server.data_lock(data):
                for args in ((), ("--restore", str(backup))):
                    result = run(data, *args)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn("锁定数据目录", result.stderr)
                    self.assertFalse((data / "shelf.json").exists())
                other = run(root / "b", "--restore", str(backup))
                self.assertEqual(other.returncode, 0, other.stderr)

            result = run(data, "--restore", str(backup))
            self.assertEqual(result.returncode, 0, result.stderr)
            shelf = json.loads((data / "shelf.json").read_text(encoding="utf-8"))
            self.assertEqual(list(shelf["items"]), ["12345678"])
