# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""Regressions for the APFS checkout path. No commits, branches or user files."""
import errno
import fcntl
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import workspace


@unittest.skipUnless(sys.platform == "darwin", "requires APFS")
class APFSCheckoutTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.source = self.root / "source"
        self.stage = self.root / "tree"
        self.index = self.root / "index"
        self.source.mkdir()
        self.stage.mkdir()
        self.git("init", "-q", "--template=")
        self.git("config", "core.autocrlf", "false")

    def git(self, *args, **kwargs):
        return workspace.git(self.source, *args, **kwargs)

    def tree(self, entries):
        records = []
        for name, mode, data in entries:
            oid = self.git("hash-object", "-w", "--stdin", stdin=data)
            records.append(os.fsencode(f"{mode} blob {oid}\t{name}\0"))
        return self.git("mktree", "-z", stdin=b"".join(records))

    def test_checkout_uses_committed_bytes_and_git_attributes(self):
        clean = "clean name\twith\nnewline"
        contents = b"baseline\n"
        base = self.tree([
            (clean, "100644", contents),
            ("run", "100755", contents),
            ("dirty", "100644", contents),
            ("deleted", "100644", contents),
            ("substituted", "100644", contents),
            ("link", "120000", b"dirty"),
            ("mode", "100644", contents),
            (".gitattributes", "100644", b"windows text eol=crlf\n"),
            ("windows", "100644", contents),
        ])
        for name in (clean, "run", "mode", "windows"):
            (self.source / name).write_bytes(contents)
        (self.source / clean).chmod(0o644)
        (self.source / "run").chmod(0o755)
        (self.source / "mode").chmod(0o755)
        (self.source / "substituted").symlink_to(clean)
        (self.source / "link").symlink_to("untracked")
        (self.source / "untracked").write_bytes(b"draft")
        (self.source / "dirty").write_bytes(b"staged\n")
        self.git("add", "--", "dirty")
        (self.source / "dirty").write_bytes(b"unsaved\n")
        index = self.source / ".git/index"
        before = index.read_bytes()
        result = workspace.materialize(self.source, self.stage, self.index, base)
        self.assertEqual(result, {"method": "clonefile", "cloned": 2, "fromGit": 7})
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual((self.source / "dirty").read_bytes(), b"unsaved\n")
        self.assertFalse((self.stage / "untracked").exists())
        self.assertEqual(os.readlink(self.stage / "link"), "dirty")
        self.assertEqual((self.stage / "windows").read_bytes(), b"baseline\r\n")
        self.assertFalse(os.access(self.stage / "mode", os.X_OK))
        self.assertTrue(os.access(self.stage / "run", os.X_OK))
        for name in (clean, "dirty", "deleted", "substituted", "mode", "run"):
            self.assertFalse((self.stage / name).is_symlink())
            self.assertEqual((self.stage / name).read_bytes(), contents)
        self.assertFalse((self.stage / clean).samefile(self.source / clean))
        (self.stage / clean).write_bytes(b"private\n")
        self.assertEqual((self.source / clean).read_bytes(), contents)
        (self.source / "run").write_bytes(b"primary\n")
        self.assertEqual((self.stage / "run").read_bytes(), contents)

    def test_parent_symlink_is_never_used_as_a_clone_source(self):
        data = b"tracked\n"
        inner = self.tree([("item", "100644", data)])
        base = self.git("mktree", "-z", stdin=f"040000 tree {inner}\tfolder\0".encode())
        other = self.root / "outside"
        other.mkdir()
        (other / "item").write_bytes(data)
        (other / "item").chmod(0o644)
        (self.source / "folder").symlink_to(other, target_is_directory=True)
        result = workspace.materialize(self.source, self.stage, self.index, base)
        self.assertEqual(result["cloned"], 0)
        self.assertEqual(result["fromGit"], 1)
        self.assertEqual((self.stage / "folder/item").read_bytes(), data)
        self.assertFalse((self.stage / "folder").is_symlink())

    def test_content_verification_crosses_read_boundaries(self):
        data = b"x" * (1024 * 1024)
        base = self.tree([("exact", "100644", data),
                          ("extra", "100644", data + b"a"),
                          ("dirty", "100644", data + b"a")])
        for name, tail in (("exact", b""), ("extra", b"a"), ("dirty", b"b")):
            (self.source / name).write_bytes(data + tail)
            (self.source / name).chmod(0o644)
        result = workspace.materialize(self.source, self.stage, self.index, base)
        self.assertEqual(result["cloned"], 2)
        self.assertEqual(result["fromGit"], 1)
        self.assertEqual((self.stage / "exact").read_bytes(), data)
        self.assertEqual((self.stage / "extra").read_bytes(), data + b"a")
        self.assertEqual((self.stage / "dirty").read_bytes(), data + b"a")
        self.assertEqual((self.source / "dirty").read_bytes(), data + b"b")

    def test_git_rechecks_the_cloned_bytes(self):
        base = self.tree([("file", "100644", b"baseline")])
        (self.source / "file").write_bytes(b"baseline")
        (self.source / "file").chmod(0o644)
        clone = workspace.clone_blob

        def changed_at_clone(libc, source_fd, target_fd, path, mode, oid):
            self.assertTrue(clone(libc, source_fd, target_fd, path, mode, oid))
            (self.stage / os.fsdecode(path)).write_bytes(b"modified")
            return True

        with patch.object(workspace, "clone_blob", changed_at_clone):
            with self.assertRaises(RuntimeError):
                workspace.materialize(self.source, self.stage, self.index, base)

    def test_multiple_batches_preserve_git_fallback_and_isolation(self):
        data = b"test\n"
        count = workspace.BATCH_SIZE + 1
        oid = self.git("hash-object", "-w", "--stdin", stdin=data)
        folder = self.source / "folder"
        folder.mkdir()
        records = []
        for n in range(count):
            name = f"example-{n:04d}"
            records.append(f"100644 blob {oid}\t{name}\0".encode())
            (folder / name).write_bytes(data if n else b"draft\n")
            (folder / name).chmod(0o644)
        tree = self.git("mktree", "-z", stdin=b"".join(records))
        base = self.git("mktree", "-z", stdin=f"040000 tree {tree}\tfolder\0".encode())
        clone = workspace.clone_blob
        barrier = threading.Barrier(2, timeout=10)

        def concurrent_clone(libc, source_fd, target_fd, path, mode, oid):
            if path in (b"folder/example-0000", f"folder/example-{count-1:04d}".encode()):
                barrier.wait()
            return clone(libc, source_fd, target_fd, path, mode, oid)

        with patch.object(workspace, "clone_blob", concurrent_clone):
            result = workspace.materialize(self.source, self.stage, self.index, base)
        self.assertEqual(result["cloned"], count - 1)
        self.assertEqual(result["fromGit"], 1)
        self.assertEqual((folder / "example-0000").read_bytes(), b"draft\n")
        self.assertEqual((self.stage / "folder/example-0000").read_bytes(), data)

    def test_only_live_reservations_use_capacity(self):
        dest = self.stage / "other"
        active = self.stage / ".prepare-owner-test"
        active.mkdir()
        with workspace.directory_fd(self.source) as lock, workspace.directory_fd(active) as fd:
            fcntl.flock(lock, fcntl.LOCK_EX)
            fcntl.flock(fd, fcntl.LOCK_EX)
            self.assertEqual(workspace.pending(self.stage, dest, lock), 1)
            fcntl.flock(fd, fcntl.LOCK_UN)
            self.assertEqual(workspace.pending(self.stage, dest, lock), 0)

    def ignored_base(self, ignored=b"node_modules/\nbuild/\ndist/\n.nuxt/\n.output/\n"):
        (self.source / ".gitignore").write_bytes(ignored)
        base = self.tree([(".gitignore", "100644", ignored),
                          ("package.json", "100644", b"{}")])
        self.git("read-tree", base)
        return base

    def test_ignored_packages_and_outputs_have_private_writes(self):
        base = self.ignored_base()
        package = self.source / "node_modules/.pnpm/example/node_modules/example"
        package.mkdir(parents=True)
        (package / "index.js").write_bytes(b"x" * 32768)
        (self.source / "node_modules/example").symlink_to(".pnpm/example/node_modules/example")
        (self.source / "node_modules/project").symlink_to("..")
        (self.source / "local.txt").write_bytes(b"private")
        for name in ("build", "dist", ".nuxt", ".output"):
            (self.source / name).mkdir()
            (self.source / name / "file").write_bytes(b"original")
        before = (self.source / ".git/index").read_bytes()
        workspace.materialize(self.source, self.stage, self.index, base)
        report = workspace.clone_artifacts(self.source, self.stage, self.index)
        self.assertEqual(set(report["paths"]), {"node_modules", "build", "dist", ".nuxt", ".output"})
        self.assertEqual((report["files"], report["symlinks"]), (5, 2))
        self.assertFalse((self.stage / "local.txt").exists())
        self.assertEqual((self.stage / "node_modules/project").resolve(), self.stage)
        clone = self.stage / "node_modules/example/index.js"
        self.assertFalse(clone.samefile(package / "index.js"))
        self.assertEqual(clone.read_bytes(), b"x" * 32768)
        clone.write_bytes(b"independent")
        (self.stage / "build/file").write_bytes(b"new")
        self.assertEqual((package / "index.js").read_bytes(), b"x" * 32768)
        self.assertEqual((self.source / "build/file").read_bytes(), b"original")
        self.assertEqual((self.source / ".git/index").read_bytes(), before)

    def test_rust_and_go_caches_require_committed_sibling_manifests(self):
        ignored = b"target/\nvendor/\n"
        (self.source / ".gitignore").write_bytes(ignored)
        for name in ("target", "vendor"):
            (self.source / name).mkdir()
            (self.source / name / "data").write_bytes(b"original")
        for name in ("Cargo.toml", "go.mod"):
            (self.source / name).write_bytes(b"untracked")
        base = self.tree([(".gitignore", "100644", ignored),
                          ("Cargo.toml", "120000", b"go.work"),
                          ("go.work", "100644", b"go 1.23\n")])
        self.git("read-tree", base)
        workspace.materialize(self.source, self.stage, self.index, base)
        report = workspace.clone_artifacts(self.source, self.stage, self.index)
        self.assertEqual(report["paths"], ["vendor"])
        self.assertFalse((self.stage / "target").exists())
        (self.stage / "vendor/data").write_bytes(b"private")
        self.assertEqual((self.source / "vendor/data").read_bytes(), b"original")

    def test_tracked_vendor_wins_and_unrelated_directories_are_skipped(self):
        (self.source / ".gitignore").write_bytes(b"target/\nvendor/\n")
        for name in ("vendor", "target"):
            (self.source / name).mkdir()
            (self.source / name / "local").write_bytes(b"local")
        self.assertEqual(workspace.artifact_roots(self.source, self.stage), [])
        (self.stage / "go.mod").write_bytes(b"module example.org/app\n")
        (self.stage / "vendor").mkdir()
        (self.stage / "vendor/modules.txt").write_bytes(b"tracked")
        self.assertEqual(workspace.artifact_roots(self.source, self.stage), [])
        (self.stage / "Cargo.toml").write_bytes(b"[workspace]\n")
        self.assertEqual(workspace.artifact_roots(self.source, self.stage), ["target"])

    def test_unignored_and_tracked_paths_are_never_overlaid(self):
        base = self.ignored_base(b"build/\n")
        (self.source / "node_modules").mkdir()
        (self.source / "node_modules/local").write_bytes(b"private")
        (self.source / "build").mkdir()
        (self.source / "build/draft").write_bytes(b"local")
        workspace.materialize(self.source, self.stage, self.index, base)
        (self.stage / "build").mkdir()
        self.assertEqual(workspace.artifact_roots(self.source, self.stage), [])

    def test_local_ignore_rule_cannot_inject_untracked_files(self):
        base = self.ignored_base(b"")
        (self.source / ".gitignore").write_bytes(b"build/\n")
        (self.source / "build").mkdir()
        (self.source / "build/draft").write_bytes(b"local")
        workspace.materialize(self.source, self.stage, self.index, base)
        with self.assertRaisesRegex(RuntimeError, "not ignored"):
            workspace.clone_artifacts(self.source, self.stage, self.index)

    def test_unsafe_artifacts_are_rejected_before_registration(self):
        registry = self.source / workspace.POOL
        registry.mkdir()
        base = self.ignored_base()
        out = self.source / "build"
        out.mkdir()
        dest = registry / "registration"
        initial = workspace.listed(self.source)
        with workspace.directory_fd(self.source) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for target in (str(self.root), "../../source", "missing"):
                link = out / "redirect"
                link.symlink_to(target)
                with self.assertRaises((RuntimeError, FileNotFoundError)):
                    workspace.add_worktree(self.source, dest, base, lock, {})
                link.unlink()
            (out / ".env.production").write_bytes(b"private")
            with self.assertRaisesRegex(RuntimeError, "sensitive"):
                workspace.add_worktree(self.source, dest, base, lock, {})
        self.assertEqual(list(registry.iterdir()), [])
        self.assertEqual(workspace.listed(self.source), initial)

    def test_clone_failure_does_not_register_or_fall_back_to_a_full_copy(self):
        registry = self.source / workspace.POOL
        registry.mkdir()
        base = self.tree([("file", "100644", b"baseline")])
        (self.source / "file").write_bytes(b"baseline")
        dest = registry / "registration"
        initial = workspace.listed(self.source)
        failure = OSError(errno.ENOTSUP, "Cloning unavailable")
        with workspace.directory_fd(self.source) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with patch.object(workspace, "clone_blob", side_effect=failure):
                with self.assertRaisesRegex(OSError, "Cloning unavailable"):
                    workspace.add_worktree(self.source, dest, base, lock, {})
        self.assertEqual(list(registry.iterdir()), [])
        self.assertEqual(workspace.listed(self.source), initial)
