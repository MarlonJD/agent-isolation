# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""Test Claude routing and shared capacity in a disposable, detached repository."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import workspace


class ClaudeRoutingTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "test project"
        self.root.mkdir()
        self.registry = self.root / workspace.POOL
        self.native = self.root / workspace.CLAUDE_POOL
        self.owner = "a" * 64
        self.file = self.root / "value.txt"
        self.git("init", "-q", "--template=")
        self.file.write_text("baseline\n")
        self.git("add", "--", "value.txt")
        base = self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                        "-c", "commit.gpgSign=false", "commit-tree", self.git("write-tree"),
                        "-m", "Temporary test data")
        self.git("update-ref", "--no-deref", "HEAD", base)
        self.file.write_text("local draft\n")
        self.before = self.git("status", "--porcelain", "-uall")

    def git(self, *args):
        return workspace.git(self.root, "--no-optional-locks", *args)

    def claude(self, mode="prepare", here=None):
        return workspace.assign(here or self.root, self.owner, mode, host="claude")

    def test_enter_by_verified_path_only_once_and_keep_edits_on_resume(self):
        self.assertEqual(self.claude("locate"), {"workspace": None, "status": "read-only"})
        self.assertFalse(self.registry.exists())
        self.assertFalse(self.native.exists())
        tree = self.native / self.owner[:20]
        first = self.claude()
        self.assertEqual(first["next"], {"tool": "EnterWorktree", "input": {"path": str(tree)}})
        self.assertEqual(first["workspace"], str(tree))
        self.assertEqual((tree / "value.txt").read_text(), "baseline\n")
        (tree / "value.txt").write_text("private edit\n")
        self.assertNotIn("next", self.claude(here=tree))
        self.assertNotIn("next", self.claude("locate"))
        self.assertEqual(self.claude()["next"], first["next"])
        self.assertEqual((tree / "value.txt").read_text(), "private edit\n")
        self.assertEqual(self.file.read_text(), "local draft\n")
        self.assertEqual(self.git("status", "--porcelain", "-uall"), self.before)
        self.assertEqual(len(workspace.listed(self.root)), 2)
        self.assertEqual(self.git("for-each-ref"), "")

    def test_existing_assignment_is_never_moved_or_recreated(self):
        tree = Path(workspace.assign(self.root, self.owner, "prepare")["workspace"])
        (tree / "value.txt").write_text("keep\n")
        self.assertEqual(self.claude()["next"]["input"], {"path": str(tree)})
        self.assertFalse(self.native.exists())
        self.assertEqual((tree / "value.txt").read_text(), "keep\n")

    def test_never_route_a_different_session_or_follow_an_untrusted_record(self):
        tree = Path(self.claude()["workspace"])
        with self.assertRaisesRegex(RuntimeError, "Another worktree"):
            workspace.assign(tree, "b" * 64, "prepare", host="claude")
        state = self.registry / (tree.name + ".json")
        record = json.loads(state.read_text())
        for change in ({"owner": "b" * 64}, {"path": str(self.root)}):
            state.write_text(json.dumps({**record, **change}))
            with self.assertRaisesRegex(RuntimeError, "Ownership mismatch"):
                self.claude()

    def test_refuse_symlink_nested_repository_and_unowned_directory(self):
        parent = self.native.parent
        parent.parent.mkdir()
        parent.symlink_to(self.root.parent, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "Unsafe workspace"):
            self.claude()
        self.assertFalse((self.root.parent / workspace.POOL).exists())
        parent.unlink()
        parent.mkdir()
        (parent / ".git").mkdir()
        with self.assertRaisesRegex(RuntimeError, "Nested repository"):
            self.claude()
        (parent / ".git").rmdir()
        self.native.mkdir()
        with self.assertRaisesRegex(RuntimeError, "Unknown workspace"):
            self.claude()
        self.assertFalse(self.registry.exists())

    @unittest.skipUnless(sys.platform == "darwin", "parallel APFS preparation")
    def test_live_claude_reservation_counts_against_codex_limit(self):
        started = threading.Event()
        finish = threading.Event()
        materialize = workspace.materialize

        def pause(*args):
            started.set()
            self.assertTrue(finish.wait(10))
            return materialize(*args)

        with ThreadPoolExecutor(1) as workers, patch.object(workspace, "LIMIT", 1), \
                patch.object(workspace, "materialize", pause):
            pending = workers.submit(self.claude)
            try:
                self.assertTrue(started.wait(10))
                with self.assertRaisesRegex(RuntimeError, "worktrees in use"):
                    workspace.assign(self.root, "b" * 64, "prepare")
            finally:
                finish.set()
            self.assertEqual(pending.result()["status"], "created")
        other = workspace.assign(self.root, "b" * 64, "prepare")
        self.assertNotIn("next", other)
        self.assertEqual(Path(other["workspace"]).parent, self.registry)
        self.assertEqual(self.git("status", "--porcelain", "-uall"), self.before)
