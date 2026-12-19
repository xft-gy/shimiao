"""Run the real macOS launcher with a local archive fixture, never the network."""

import hashlib
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class BootstrapTests(unittest.TestCase):
    def test_pin_and_verify_before_extracting(self):
        for launcher, verify, extract in (
            ("setup-auto.command", "/usr/bin/shasum", "/usr/bin/tar"),
            ("setup-auto.bat", "Get-FileHash", 'tar.exe" -xzf'),
        ):
            script = (ROOT / launcher).read_text(encoding="utf-8")
            self.assertEqual(len(re.findall("[a-f0-9]{64}", script)), 2)
            self.assertIn(
                "https://github.com/astral-sh/python-build-standalone/releases/download/",
                script,
            )
            self.assertLess(script.index(verify), script.index(extract))
            self.assertIn("--proto-redir", script)
            self.assertNotIn("--insecure", script)

    @unittest.skipUnless(
        sys.platform == "darwin" and (3, 10) <= sys.version_info[:2] <= (3, 13),
        "needs macOS runtime",
    )
    def test_untrusted_archive_rejected_verified_fixture_installed_locally(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "拾秒 offline"
            root.mkdir()
            archive = root / "offline.tgz"
            stub = root / "python3"
            stub.symlink_to(sys.executable)
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(stub, "python/bin/python3")
            payload = archive.read_bytes()
            sha = hashlib.sha256(payload).hexdigest()
            (root / "setup_auto.py").write_text(
                "from pathlib import Path\nPath('started').touch()\n"
            )
            script = (ROOT / "setup-auto.command").read_text()
            script = (
                script[: script.index("for candidate in")]
                + script[script.index("# https://github.com/") :]
            )
            script = re.sub("[a-f0-9]{64}", sha, script)
            begin = script.index("/usr/bin/curl ")
            end = script.index(" || {", begin)
            script = (
                script[:begin] + 'cp offline.tgz "$stage/python.tgz"' + script[end:]
            )
            self.assertNotIn("/usr/bin/curl", script)
            target = root / "setup-auto.command"
            target.write_text(script)

            def run():
                return subprocess.run(
                    ["/bin/zsh", "-f", str(target)],
                    cwd=root,
                    env=dict(os.environ, HOME=tmp),
                    capture_output=True,
                    timeout=15,
                )

            archive.write_bytes(payload + b"broken")
            self.assertNotEqual(run().returncode, 0)
            self.assertFalse((root / "started").exists())
            self.assertEqual(list((root / ".cache").iterdir()), [])
            archive.write_bytes(payload)
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((root / "started").exists())
            self.assertEqual(len(list((root / ".cache").iterdir())), 1)
