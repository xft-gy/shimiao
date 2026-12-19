"""Run the installer against a synthetic checkout and a disposable home."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import install_skill


class InstallSkillTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.dest = self.root / "共享 skills"
        self.target = self.dest / "shimiao"
        self.source = self.root / "skills" / "shimiao"
        self.files = {
            "SKILL.md": b"# test skill",
            "agents/openai.yaml": b"interface: {}",
            "scripts/search.py": b"print('test')",
        }
        for name, data in self.files.items():
            path = self.source / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.script = self.root / "install_skill.py"
        shutil.copyfile(install_skill.__file__, self.script)

    def cli(self, *args, success=True):
        env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        result = subprocess.run(
            [sys.executable, "-B", str(self.script), *map(str, args)],
            cwd=self.home,
            env=env,
            capture_output=True,
        )
        self.assertEqual(result.returncode == 0, success, result.stderr)
        self.assertNotIn(b"Traceback", result.stderr)

    def test_default_installs_only_skill_files(self):
        (self.source / "port.txt").write_bytes(b"4567\n")
        (self.source / "scripts" / "private.json").write_bytes(b"{}")
        self.cli()
        target = self.home / ".agents" / "skills" / "shimiao"
        self.assertEqual(
            {
                p.relative_to(target).as_posix(): p.read_bytes()
                for p in target.rglob("*")
                if p.is_file()
            },
            {**self.files, "port.txt": b"18357\n"},
        )

    def test_reinstall_preserves_custom_port_and_unrelated_files(self):
        self.cli("--dest", self.dest, "--port", "29108")
        extra = self.target / "notes.txt"
        other = self.dest / "other" / "SKILL.md"
        other.parent.mkdir()
        for path in (extra, other):
            path.write_bytes(b"keep")
        config = self.target / "port.txt"
        self.cli("--dest", self.dest)
        self.assertEqual(config.read_bytes(), b"29108\n")
        self.cli("--dest", self.dest, "--port", "18360")
        self.assertEqual(config.read_bytes(), b"18360\n")
        for path in (extra, other):
            self.assertEqual(path.read_bytes(), b"keep")

    def test_invalid_input_or_missing_source_never_publishes(self):
        for port in ("0", "-1", "65536", "bad"):
            self.cli("--dest", self.dest, "--port", port, success=False)
        (self.source / "scripts/search.py").unlink()
        self.cli("--dest", self.dest, success=False)
        self.assertFalse(self.dest.exists())

    def test_existing_skill_is_protected(self):
        self.target.mkdir(parents=True)
        skill = self.target / "SKILL.md"
        skill.write_bytes(b"other skill")
        self.cli("--dest", self.dest, success=False)
        self.assertEqual(list(self.target.iterdir()), [skill])
        self.assertEqual(skill.read_bytes(), b"other skill")

    def test_local_edits_block_port_updates(self):
        self.cli("--dest", self.dest)
        for name in (*self.files, "port.txt"):
            path = self.target / name
            original = path.read_bytes()
            path.write_bytes(b"!" * len(original))
            self.cli("--dest", self.dest, "--port", "29108", success=False)
            self.assertEqual(path.read_bytes(), b"!" * len(original))
            path.write_bytes(original)
            self.assertEqual((self.target / "port.txt").read_bytes(), b"18357\n")

    def test_hardlinked_config_is_protected(self):
        self.cli("--dest", self.dest)
        config = self.target / "port.txt"
        alias = self.root / "other.txt"
        os.link(config, alias)
        self.cli("--dest", self.dest, "--port", "29108", success=False)
        self.assertTrue(config.samefile(alias))
        self.assertEqual(config.read_bytes(), b"18357\n")

    def test_links_are_never_followed(self):
        self.cli("--dest", self.dest)
        for path in (
            self.target / "port.txt",
            self.target / "scripts",
            self.target,
            self.dest,
            self.source / "SKILL.md",
        ):
            original = path.rename(path.with_suffix(".real"))
            try:
                path.symlink_to(original, target_is_directory=original.is_dir())
            except OSError as exc:
                self.skipTest(f"Symlinks unavailable: {exc}")
            self.cli("--dest", self.dest, "--port", "29108", success=False)
            self.assertTrue(path.is_symlink())
            path.unlink()
            original.rename(path)
            self.assertEqual((self.target / "port.txt").read_bytes(), b"18357\n")

    def test_failed_publish_leaves_no_incomplete_skill(self):
        with (
            patch.object(install_skill, "SOURCE", self.source),
            patch.object(Path, "rename", side_effect=PermissionError),
            self.assertRaises(PermissionError),
        ):
            install_skill.install(self.dest)
        self.assertEqual(list(self.dest.iterdir()), [])
