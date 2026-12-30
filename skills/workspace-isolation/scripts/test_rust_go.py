# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""Offline builds with two real worktrees and a local Go dependency."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

import workspace


@unittest.skipUnless(sys.platform == "darwin" and shutil.which("cargo") and shutil.which("go"),
                     "requires APFS, Cargo and Go")
class ParallelBuildTest(unittest.TestCase):
    def command(self, cwd, *args):
        proc = subprocess.run(args, cwd=cwd, env=self.env, capture_output=True,
                              text=True, timeout=120)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.env = dict(os.environ, GOCACHE=str(base / "cache"), GOPATH=str(base / "gopath"),
                        GOPROXY="off", GOWORK="off", GOENV="off", GOFLAGS="", GOTOOLCHAIN="local",
                        GOTELEMETRY="off", CGO_ENABLED="0", CARGO_NET_OFFLINE="true",
                        CARGO_HOME=str(base / "cargo"), CARGO_TARGET_DIR="target")
        self.root = base / "sample"
        rust, go = self.root / "rust", self.root / "go"
        (rust / "src").mkdir(parents=True)
        (go / "lib").mkdir(parents=True)
        (self.root / ".gitignore").write_text("/rust/target/\n/go/vendor/\n/go/demo\n")
        (rust / "Cargo.toml").write_text('[package]\nname="demo"\nversion="0.1.0"\nedition="2021"\n')
        (rust / "src/main.rs").write_text(
            'fn main() { println!("initial {}", env!("CARGO_MANIFEST_DIR")); }\n')
        (go / "go.mod").write_text("module example.org/demo\n\ngo 1.20\n\n"
                                   "require example.org/lib v0.0.0\nreplace example.org/lib => ./lib\n")
        (go / "lib/go.mod").write_text("module example.org/lib\n\ngo 1.20\n")
        (go / "lib/value.go").write_text('package lib\nconst Value = "initial"\n')
        (go / "main.go").write_text('package main\nimport "fmt"\nimport "example.org/lib"\n'
                                    'func main(){ fmt.Println(lib.Value) }\n')
        self.command(rust, "cargo", "build", "--offline")
        self.command(go, "go", "mod", "vendor")
        workspace.git(self.root, "init", "-q", "--template=")
        workspace.git(self.root, "add", "--", ".")
        commit = workspace.git(self.root, "-c", "user.name=Fixture", "-c",
                               "user.email=test@example.invalid", "-c", "commit.gpgSign=false",
                               "commit-tree", workspace.git(self.root, "write-tree"), "-m", "Fixture")
        workspace.git(self.root, "update-ref", "--no-deref", "HEAD", commit)

    def build(self, host, owner):
        result = workspace.assign(self.root, owner, "prepare", host=host)
        tree = Path(result["workspace"])
        self.assertEqual(set(result["storage"]["artifacts"]["paths"]), {"rust/target", "go/vendor"})
        rust, go = tree / "rust", tree / "go"
        for name in ("rust/target/debug/demo", "go/vendor/example.org/lib/value.go"):
            self.assertFalse((tree / name).samefile(self.root / name))
        # Even unchanged sources must not silently run the primary's embedded path.
        self.command(rust, "cargo", "build", "--offline", "--locked")
        self.assertEqual(self.command(rust, "target/debug/demo"), f"initial {rust}")
        for path in (rust / "src/main.rs", go / "vendor/example.org/lib/value.go"):
            path.write_text(path.read_text().replace("initial", host))
        self.command(rust, "cargo", "build", "--offline", "--locked")
        self.command(go, "go", "build", "-mod=vendor", "-o", "demo", ".")
        return tree

    def test_parallel_builds_and_resume(self):
        index = self.root / ".git/index"
        before = index.read_bytes()
        sessions = [("codex", "a" * 64), ("claude", "b" * 64)]
        with ThreadPoolExecutor(max_workers=2) as workers:
            jobs = [workers.submit(self.build, *session) for session in sessions]
            trees = [job.result() for job in jobs]
        self.assertNotEqual(*trees)
        for (host, owner), tree in zip(sessions, trees):
            resumed = workspace.assign(tree, owner, "prepare", host=host)
            self.assertEqual(resumed["status"], "resumed")
            self.assertEqual(resumed["workspace"], str(tree))
            self.assertEqual(self.command(tree / "go", "./demo"), host)
            self.assertEqual(self.command(tree / "rust", "target/debug/demo"), f"{host} {tree}/rust")
            self.assertEqual(workspace.git(tree, "diff", "--name-only"), "rust/src/main.rs")
        self.assertEqual(self.command(self.root / "rust", "target/debug/demo"), f"initial {self.root}/rust")
        self.assertEqual((self.root / "go/vendor/example.org/lib/value.go").read_bytes(),
                         (self.root / "go/lib/value.go").read_bytes())
        self.assertEqual(index.read_bytes(), before)
        self.assertEqual(workspace.git(self.root, "--no-optional-locks", "status", "--porcelain"), "")
