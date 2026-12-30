# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""Offline tests of the real uv installer in disposable session worktrees."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import workspace


def wheel(directory, version):
    """A small package with an entry point that has to survive the final rename."""
    info = f"probe-{version}.dist-info"
    files = {
        "probe.py": f"def main():\n    print('{version}')\n",
        info + "/METADATA": f"Metadata-Version: 2.1\nName: probe\nVersion: {version}\n",
        info + "/WHEEL": "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        info + "/entry_points.txt": "[console_scripts]\nprobe = probe:main\n",
    }
    record = info + "/RECORD"
    files[record] = "".join(f"{name},,\n" for name in [*files, record])
    with ZipFile(directory / f"probe-{version}-py3-none-any.whl", "w") as package:
        for name, content in files.items():
            package.writestr(name, content)


class PythonTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "project with spaces"
        self.root.mkdir()
        self.wheels = self.base / "wheels"
        self.wheels.mkdir()
        env = patch.dict(os.environ, UV_CACHE_DIR=str(self.base / "cache"), UV_OFFLINE="1",
                         UV_NO_INDEX="1", UV_FIND_LINKS=str(self.wheels),
                         UV_PYTHON_DOWNLOADS="never", PYTHONDONTWRITEBYTECODE="1")
        env.start()
        self.addCleanup(env.stop)
        workspace.git(self.root, "init", "-q", "--template=")

    def snapshot(self):
        def git(*args):
            return workspace.git(self.root, *args)

        git("add", "--", ".")
        commit = git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                     "-c", "commit.gpgSign=false", "commit-tree", git("write-tree"),
                     "-m", "Local test data")
        git("update-ref", "--no-deref", "HEAD", commit)

    def prepare(self, host="codex", mode="prepare"):
        owner = ("a" if host == "codex" else "b") * 64
        return workspace.assign(self.root, owner, mode, host=host)

    def test_no_uv_for_read_only_or_unrelated_repositories(self):
        (self.root / "package.json").write_text("{}")
        self.snapshot()
        (self.root / "requirements.txt").write_text("uncommitted\n")
        with patch("workspace.prepare_python", side_effect=AssertionError):
            self.assertEqual(self.prepare(mode="locate")["status"], "read-only")
        with patch("workspace.shutil.which", side_effect=AssertionError):
            result = self.prepare()
        self.assertNotIn("python", result)
        self.assertFalse((Path(result["workspace"]) / ".venv").exists())

    def test_unsafe_destinations_and_manifests_are_never_used(self):
        (self.root / "script.py").write_text("")
        foreign = self.base / "other"
        foreign.mkdir()
        (self.root / ".venv").symlink_to(foreign)
        with self.assertRaisesRegex(RuntimeError, "Unsafe"):
            workspace.prepare_python(self.root)
        (self.root / ".venv").unlink()
        (self.root / "requirements.txt").symlink_to(foreign / "missing")
        with self.assertRaisesRegex(RuntimeError, "regular file"):
            workspace.prepare_python(self.root)
        self.assertEqual(list(foreign.iterdir()), [])

    def test_never_replace_a_tracked_environment(self):
        (self.root / ".venv").mkdir()
        (self.root / ".venv/config").write_text("keep")
        (self.root / "example.py").write_text("")
        workspace.git(self.root, "add", "-f", ".venv/config")
        with self.assertRaisesRegex(RuntimeError, "tracked .venv"):
            workspace.prepare_python(self.root)
        self.assertEqual((self.root / ".venv/config").read_text(), "keep")

    def test_missing_uv_preserves_the_new_assignment_without_publishing_an_environment(self):
        (self.root / "demo.py").write_text("print(42)\n")
        self.snapshot()
        with patch("workspace.shutil.which", return_value=None):
            self.assertIsNone(self.prepare(mode="locate")["workspace"])
            with self.assertRaisesRegex(RuntimeError, "require uv"):
                self.prepare()
            tree = Path(self.prepare(mode="locate")["workspace"])
        self.assertFalse((tree / ".venv").exists())
        self.assertEqual(workspace.listed(self.root), [self.root, tree])
        self.assertEqual(workspace.git(tree, "status", "--porcelain"), "")

    @unittest.skipUnless(shutil.which("uv"), "requires uv")
    def test_script_only_creates_an_empty_environment_and_preserves_it(self):
        (self.root / "demo.py").write_text("")
        self.snapshot()
        result = self.prepare()
        self.assertIsNone(result["python"]["dependencies"])
        tree = Path(result["workspace"])
        self.assertTrue((tree / ".venv/bin/python").is_file())
        (tree / ".venv/keep").write_text("local")
        self.assertEqual(self.prepare()["python"]["status"], "reused")
        self.assertEqual((tree / ".venv/keep").read_text(), "local")
        self.assertFalse((self.root / ".venv").exists())
        self.assertEqual(workspace.git(tree, "status", "--porcelain"), "")

    @unittest.skipUnless(shutil.which("uv"), "requires uv")
    def test_locked_versions_and_entry_points_are_private_across_hosts(self):
        for version in ("1.0", "2.0"):
            wheel(self.wheels, version)
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "sample"\nversion = "1"\nrequires-python = ">=3.9"\n'
            'dependencies = ["probe==1.0"]\n')
        (self.root / ".python-version").write_text(f"{sys.version_info.major}.{sys.version_info.minor}\n")
        subprocess.run(["uv", "--no-config", "lock"], cwd=self.root, capture_output=True, check=True)
        (self.root / "requirements.txt").write_text("unused==0")
        self.snapshot()
        original = self.root / ".venv"
        original.mkdir()
        (original / "keep").write_text("draft")
        lock = (self.root / "uv.lock").read_bytes()
        with patch.dict(os.environ, UV_PROJECT_ENVIRONMENT=str(original), VIRTUAL_ENV=str(original),
                        UV_TARGET=str(original), UV_LINK_MODE="hardlink", UV_SYSTEM_PYTHON="1"):
            with ThreadPoolExecutor(2) as pool:
                a, b = pool.map(self.prepare, ["codex", "claude"])
        self.assertEqual(b["next"]["input"]["path"], b["workspace"])
        for item in (a, b):
            self.assertEqual(item["python"]["dependencies"], "uv.lock")
            self.assertGreater(item["timingMs"]["python"], 0)
            tree = Path(item["workspace"])
            self.assertEqual(Path(item["python"]["path"]), tree / ".venv")
            self.assertEqual((tree / "uv.lock").read_bytes(), lock)
            self.assertEqual(workspace.git(tree, "status", "--porcelain"), "")

        def package(result):
            code = "import sys,probe; print(sys.prefix); print(probe.__file__)"
            paths = subprocess.check_output([result["python"]["interpreter"], "-I", "-B",
                                             "-c", code], text=True).splitlines()
            self.assertEqual(paths[0], result["python"]["path"])
            self.assertTrue(Path(paths[1]).resolve().is_relative_to(Path(paths[0])))
            return Path(paths[1])

        def probe(result):
            command = Path(result["python"]["path"]) / "bin/probe"
            return subprocess.check_output([command], text=True, cwd=self.base).strip()

        first, second = package(a), package(b)
        self.assertFalse(first.samefile(second))
        self.assertEqual((probe(a), probe(b)), ("1.0", "1.0"))
        with first.open("a") as f:
            f.write("# private\n")
        self.assertNotIn("private", second.read_text())
        subprocess.run(["uv", "--no-config", "pip", "install", "--link-mode", "clone",
                        "--python", b["python"]["interpreter"], "probe==2.0"], check=True,
                       cwd=b["workspace"], capture_output=True)
        with patch("workspace.shutil.which", side_effect=AssertionError):
            again = self.prepare("claude")
            self.assertEqual(again["python"]["status"], "reused")
            self.assertNotIn("python", self.prepare("claude", "locate"))
        self.assertEqual((probe(a), probe(again)), ("1.0", "2.0"))
        self.assertEqual(list(original.iterdir()), [original / "keep"])
        self.assertEqual((original / "keep").read_text(), "draft")
        self.assertEqual((self.root / "uv.lock").read_bytes(), lock)

    @unittest.skipUnless(shutil.which("uv"), "requires uv")
    def test_failed_setup_retries_the_same_assignment_without_partial_packages(self):
        (self.root / "requirements.txt").write_text("probe==1.0\n")
        self.snapshot()
        with self.assertRaisesRegex(RuntimeError, "uv pip failed"):
            self.prepare()
        tree = Path(self.prepare(mode="locate")["workspace"])
        self.assertFalse((tree / ".venv").exists())
        self.assertFalse(list(tree.glob(".prepare-python-*")))
        wheel(self.wheels, "1.0")
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(self.prepare, ["codex", "codex"]))
        self.assertEqual(sorted(r["python"]["status"] for r in results), ["created", "reused"])
        self.assertEqual(workspace.listed(self.root), [self.root, tree])
        self.assertEqual(workspace.git(tree, "status", "--porcelain"), "")

    @unittest.skipUnless(shutil.which("uv"), "requires uv")
    def test_unlocked_project_installs_static_dependencies_without_writing_a_lock(self):
        wheel(self.wheels, "2.0")
        (self.root / "pyproject.toml").write_text(
            '[project]\nname = "example"\nversion = "1"\ndependencies = ["probe==2.0"]\n')
        self.snapshot()
        result = self.prepare()
        tree = Path(result["workspace"])
        self.assertEqual(result["python"]["dependencies"], "pyproject.toml")
        self.assertFalse((tree / "uv.lock").exists())
        self.assertTrue((tree / ".venv/bin/probe").is_file())
        self.assertEqual(workspace.git(tree, "status", "--porcelain"), "")
