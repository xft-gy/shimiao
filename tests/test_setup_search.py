"""Exercise the model installer offline with tiny fixtures and no ML packages."""

import hashlib
import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import setup_search as setup

PARTS = [b"tokenizer", b"weights"]
FILES = tuple(
    (remote, len(data), hashlib.sha256(data).hexdigest())
    for (remote, _, _), data in zip(setup.FILES, PARTS)
)


class SetupSearchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for p in (
            patch("sys.stdout", new_callable=io.StringIO),
            patch.dict(os.environ, SHIMIAO_DATA=str(self.root)),
            patch.object(setup, "FILES", FILES),
            patch.object(setup, "smoke_test"),
            patch.object(setup, "urlopen", side_effect=map(io.BytesIO, PARTS)),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.dest = setup.model_path()

    def test_check_only_never_downloads_or_creates_directories(self):
        with self.assertRaises(SystemExit):
            setup.install_model(check_only=True)
        self.assertFalse(self.dest.parent.exists())
        setup.urlopen.assert_not_called()
        setup.smoke_test.assert_not_called()

    def test_install_reuse_and_detect_same_size_corruption(self):
        setup.install_model()
        self.assertTrue(setup.valid_model(self.dest))
        for (remote, _, _), call in zip(FILES, setup.urlopen.call_args_list):
            self.assertTrue(call.args[0].endswith(f"/{setup.REVISION}/{remote}"))
            self.assertGreater(call.kwargs["timeout"], 0)
        setup.install_model()
        setup.install_model(check_only=True)
        self.assertEqual(setup.urlopen.call_count, 2)
        for (remote, _, _), data in zip(FILES, PARTS):
            file = self.dest / Path(remote).name
            file.write_bytes(b"!" * len(data))
            self.assertFalse(setup.valid_model(self.dest))
            file.write_bytes(data)

    def test_bad_download_cannot_replace_previous_files(self):
        self.dest.mkdir(parents=True)
        old = self.dest / "tokenizer.json"
        old.write_bytes(b"old")
        for broken in (b"", PARTS[1] + b"!", PARTS[1].upper()):
            setup.urlopen.side_effect = [io.BytesIO(PARTS[0]), io.BytesIO(broken)]
            with self.assertRaises(SystemExit):
                setup.install_model()
            self.assertEqual(old.read_bytes(), b"old")
            self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])
        setup.smoke_test.assert_not_called()

    def test_failed_rename_restores_previous_directory(self):
        self.dest.mkdir(parents=True)
        old = self.dest / "tokenizer.json"
        old.write_bytes(b"old")
        rename = Path.rename

        def fail_publish(source, destination):
            if source.name == "new":
                raise PermissionError
            return rename(source, destination)

        with (
            patch.object(Path, "rename", fail_publish),
            self.assertRaises(PermissionError),
        ):
            setup.install_model()
        self.assertEqual(old.read_bytes(), b"old")
        self.assertEqual(list(self.dest.parent.iterdir()), [self.dest])

    def test_existing_venv_installs_search_only_then_opens_server(self):
        python = (
            self.root
            / ".venv"
            / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        )
        python.parent.mkdir(parents=True)
        python.touch()
        with (
            patch.object(setup, "ROOT", self.root),
            patch("subprocess.run") as run,
            patch("venv.create") as create,
        ):
            setup.install()
        create.assert_not_called()
        pip, model, server = [call.args[0] for call in run.call_args_list]
        self.assertEqual(pip[:4], [str(python), "-m", "pip", "install"])
        self.assertEqual(
            [arg.split(">")[0] for arg in pip[4:]],
            ["numpy", "tokenizers", "onnxruntime"],
        )
        self.assertEqual(
            model, [str(python), "-B", str(self.root / "setup_search.py"), "--model"]
        )
        self.assertEqual(
            server, [str(python), "-B", str(self.root / "server.py"), "--open"]
        )
