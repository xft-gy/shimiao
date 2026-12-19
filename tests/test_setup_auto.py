"""Exercise all installer paths with a fake venv and no network or child processes."""

import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import setup_auto
import setup_index
import setup_search


class SetupAutoTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "拾秒 test"
        self.root.mkdir()
        self.env = self.root / ".venv"
        self.python = self.env / (
            "Scripts/python.exe" if os.name == "nt" else "bin/python"
        )
        self.data = self.root / "existing library"
        self.data.mkdir()
        (self.data / "shelf.json").write_bytes(b"existing data")

        def start(patcher):
            result = patcher.start()
            self.addCleanup(patcher.stop)
            return result

        start(patch("sys.stdout", new_callable=io.StringIO))
        start(patch("sys.version_info", (3, 12, 0)))
        start(patch.dict(os.environ, {"SHIMIAO_DATA": str(self.data)}, clear=True))
        for module in (setup_index, setup_search, setup_auto):
            start(patch.object(module, "ROOT", self.root))
        self.run = start(patch("subprocess.run"))
        self.create = start(patch("venv.create", side_effect=self.fake_create))

    def fake_create(self, env, *, with_pip):
        self.assertEqual(env, self.env)
        self.assertTrue(with_pip)
        self.python.parent.mkdir(parents=True)
        self.python.touch()

    def tearDown(self):
        self.assertEqual((self.data / "shelf.json").read_bytes(), b"existing data")
        self.assertNotIn("SHIMIAO_ONBOARD", os.environ)

    def models(self):
        for source, names in (
            (setup_index, setup_index.FILES),
            (setup_search, [Path(item[0]).name for item in setup_search.FILES]),
        ):
            source.model_path().mkdir(parents=True, exist_ok=True)
            for name in names:
                (source.model_path() / name).write_bytes(b"test")

    def environment(self):
        step = self.run.call_args
        self.assertEqual(step.args[0][-2:], [str(self.root / "server.py"), "--open"])
        self.assertEqual(step.kwargs["env"]["SHIMIAO_ONBOARD"], "1")
        return step.kwargs["env"]["SHIMIAO_SETUP_MISSING"]

    def test_fresh_install_resolves_once_then_verifies_before_opening(self):
        with patch.object(
            setup_auto, "_probe", side_effect=lambda p, c: c != setup_auto.BROWSER
        ):
            setup_auto.install()
        self.create.assert_called_once_with(self.env, with_pip=True)
        pip, browser, search, audio, server = self.run.call_args_list
        exe = str(self.python)
        self.assertEqual(
            pip.args[0],
            [
                exe,
                "-I",
                "-m",
                "pip",
                "install",
                *setup_index.REQUIREMENTS,
                *setup_search.REQUIREMENTS,
            ],
        )
        self.assertEqual(pip.kwargs["env"]["PIP_REQUIRE_VIRTUALENV"], "1")
        self.assertEqual(
            browser.args[0], [exe, "-m", "playwright", "install", "chromium"]
        )
        for step, script in ((audio, "setup_index.py"), (search, "setup_search.py")):
            self.assertEqual(
                step.args[0], [exe, "-EsB", str(self.root / script), "--model"]
            )
        for step in self.run.call_args_list:
            self.assertTrue(step.kwargs["check"])
            if step != server:
                self.assertNotIn("SHIMIAO_ONBOARD", step.kwargs.get("env", {}))
        self.assertEqual(self.environment(), "")

    def test_repeat_skips_pip_browser_and_models_until_changed(self):
        os.environ.update(
            SHIMIAO_USE_CHROME="1", SHIMIAO_MODEL=str(self.data / "shared")
        )
        self.models()
        with patch.object(setup_auto, "_probe", return_value=True):
            setup_auto.install()
            self.assertFalse(
                any("chromium" in step.args[0] for step in self.run.call_args_list)
            )
            self.run.reset_mock()
            setup_auto.install()
            self.create.assert_called_once()
            self.run.assert_called_once()
            self.assertEqual(self.environment(), "")
            self.assertEqual(
                self.run.call_args.kwargs["env"]["SHIMIAO_MODEL"],
                str(self.data / "shared"),
            )
            self.run.reset_mock()
            (setup_index.model_path() / "model.bin").unlink()
            setup_auto.install()
            self.assertEqual(self.run.call_count, 2)
            self.assertEqual(
                self.run.call_args_list[0].args[0][-2],
                str(self.root / "setup_index.py"),
            )

    def test_one_failure_leaves_others_usable_and_retries_just_missing_model(self):
        self.models()
        with patch.object(setup_auto, "_probe", return_value=True):
            self.run.side_effect = [
                None,
                subprocess.CalledProcessError(1, "test"),
                None,
                None,
            ]
            setup_auto.install()
            self.assertEqual(self.environment(), "search")
            self.run.reset_mock(side_effect=True)
            setup_auto.install()
            self.assertEqual(self.environment(), "")
            self.assertEqual(self.run.call_count, 2)
            self.assertEqual(
                self.run.call_args_list[0].args[0][-2],
                str(self.root / "setup_search.py"),
            )

    def test_browser_failure_preserves_search_and_audio(self):
        with patch.object(
            setup_auto, "_probe", side_effect=lambda p, c: c != setup_auto.BROWSER
        ):
            self.run.side_effect = [
                None,
                subprocess.CalledProcessError(1, "test"),
                None,
                None,
                None,
            ]
            setup_auto.install()
            self.assertEqual(self.environment(), "sync")

    def test_without_dependencies_launch_basic_and_do_not_mark_done(self):
        with patch.object(setup_auto, "_probe", return_value=True):
            self.run.side_effect = [subprocess.CalledProcessError(1, "test"), None]
            setup_auto.install()
            self.assertEqual(self.environment(), "sync,search,asr")
            self.assertFalse((self.env / "shimiao-setup.local").exists())

    def test_cannot_bootstrap_into_global_interpreter(self):
        with patch.object(setup_auto, "_probe", return_value=False):
            setup_auto.install()
            self.run.assert_called_once()
            self.assertEqual(self.environment(), "sync,search,asr")

    def test_basic_skips_venv_and_network(self):
        setup_auto.install(basic=True)
        self.run.assert_called_once()
        self.assertEqual(self.environment(), "sync,search,asr")
        self.create.assert_not_called()

    def test_broken_pip_recovers_inside_venv(self):
        with patch.object(
            setup_auto, "_probe", side_effect=lambda p, c: c != "import pip"
        ):
            setup_auto.install()
            self.assertEqual(
                self.run.call_args_list[0].args[0][-2:], ["ensurepip", "--upgrade"]
            )

    def test_old_python_without_project_env_stops_before_touching_disk(self):
        with patch("sys.version_info", (3, 9)), self.assertRaises(SystemExit):
            setup_auto.install()
        self.create.assert_not_called()
        self.run.assert_not_called()

    def test_original_index_installer_still_runs_independently(self):
        setup_index.install()
        pip, browser, model, server = self.run.call_args_list
        self.assertEqual(
            [arg.split(">")[0].split("=")[0] for arg in pip.args[0][4:]],
            ["playwright", "faster-whisper", "zhconv", "huggingface-hub"],
        )
        self.assertEqual(browser.args[0][-1], "chromium")
        self.assertEqual(
            model.args[0][-2:], [str(self.root / "setup_index.py"), "--model"]
        )
        self.assertEqual(server.args[0][-2:], [str(self.root / "server.py"), "--open"])
        self.assertNotIn("env", server.kwargs)
