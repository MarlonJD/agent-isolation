# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""Measure a disposable detached Git fixture on macOS. Never touch the source checkout."""
import argparse
import concurrent.futures
import ctypes
import json
import os
from pathlib import Path
import secrets
import struct
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
import workspace


def git(repo, *args):
    return workspace.git(repo, "--no-optional-locks", *args)


def snapshot(source):
    # Import only committed data into a brand-new, private fixture on the local disk.
    base = git(source, "rev-parse", "--verify", "HEAD^{commit}")
    fmt = git(source, "rev-parse", "--show-object-format")
    root = Path(tempfile.mkdtemp(prefix="agent-isolation-apfs-")).resolve() / "snapshot"
    root.mkdir(mode=0o700)
    print("Retained fixture", root.parent, "commit", base, flush=True)
    git(root, "init", "--quiet", "--template=", "--object-format=" + fmt)
    git(root, "fetch", "--quiet", "--depth=1", "--no-tags", "--no-write-fetch-head",
        "--no-recurse-submodules", str(source), base)
    git(root, "update-ref", "--no-deref", "HEAD", base)
    git(root, "read-tree", "-u", "-m", base)
    return root


def physical(path):
    # Darwin getattrlist(2), ATTR_CMNEXT_PRIVATESIZE and ATTR_CMNEXT_CLONEID.
    # Request the returned attribute bitmap and never follow a link.
    query = struct.pack("=HH5I", 5, 0, 0x80000000, 0, 0, 0, 0x108)
    buf = ctypes.create_string_buffer(64)
    if getattrlist(os.fsencode(path), query, buf, len(buf), 0x21):
        raise OSError(ctypes.get_errno(), "getattrlist failed", str(path))
    length, *attrs = struct.unpack_from("=6I", buf)
    if length < 40 or attrs[-1] & 0x108 != 0x108:
        raise RuntimeError("APFS private size or clone ID unavailable")
    return struct.unpack_from("=qQ", buf, 24)


def measure(tree, paths, links):
    files = [tree / p for p in paths]
    stats = [physical(p) for p in files]
    admin = Path(git(tree, "rev-parse", "--absolute-git-dir"))
    meta = [p for p in admin.rglob("*") if p.is_file() and not p.is_symlink()]
    meta.append(tree / ".git")
    assignment = tree.with_suffix(".json")
    if assignment.exists():
        meta.append(assignment)
    return {
        "privateDataBytes": sum(s[0] for s in stats),
        "privateSymlinkBytes": sum(physical(tree / p)[0] for p in links),
        "privateAdminBytes": sum(physical(p)[0] for p in meta),
        "cloneIds": [s[1] for s in stats],
    }


def verify_replacement(root, control, trees, path, original, chunks):
    # Simulate an editor saving via write-to-temp and rename in only one session.
    target = trees[0] / path
    replacement = chunks[0] + original[len(chunks[0]):]
    with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
        tmp.write(replacement)
        tmp.flush()
        os.fsync(tmp.fileno())
        os.fchmod(tmp.fileno(), target.stat().st_mode & 0o777)
    os.replace(tmp.name, target)
    assert target.read_bytes() == replacement
    print("After full editor save, file private bytes", physical(target)[0])

    # Staging this file changes only its own index. Measure before adding Git objects.
    git(trees[0], "--literal-pathspecs", "add", "--", path)
    assert git(trees[0], "diff", "--cached", "--name-only", "-z") == path + "\0"
    assert not git(trees[0], "diff", "--name-only")
    for t, block in zip(trees[1:], chunks[1:]):
        assert (t / path).read_bytes() == block + original[len(block):]
        assert not git(t, "diff", "--cached", "--name-only")
        assert git(t, "diff", "--name-only", "-z") == path + "\0"
    for t in (root, control):
        assert (t / path).read_bytes() == original
        assert not git(t, "status", "--porcelain", "-uall")


def verify(root):
    control = root.parent / "standard"
    base = git(root, "rev-parse", "HEAD")
    assert len(workspace.listed(root)) == 1 and not git(root, "status", "--porcelain")
    start = time.monotonic()
    git(root, "worktree", "add", "--detach", "--quiet", str(control), base)
    print("Standard checkout seconds", round(time.monotonic() - start, 3), flush=True)
    owners = [secrets.token_hex(32) for _ in range(3)]  # Test keys, never passed as client IDs.
    barrier = threading.Barrier(len(owners), timeout=60)

    def allocate(key):
        barrier.wait()
        return workspace.assign(root, key, "prepare")

    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(len(owners)) as workers:
        created = list(workers.map(allocate, owners))
    print("Three allocation requests seconds", round(time.monotonic() - start, 3), flush=True)
    trees = [Path(r["workspace"]) for r in created]
    assert all(r["status"] == "created" and r["storage"]["method"] == "clonefile"
               for r in created)
    print("Worktrees", json.dumps(created), flush=True)
    assert len(set(trees)) == len(owners)
    all_trees = [root, control, *trees]
    assert len({git(t, "rev-parse", "--path-format=absolute", "--git-path", "index")
                for t in all_trees}) == len(all_trees)
    for t in all_trees:
        assert git(t, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"
        assert git(t, "rev-parse", "HEAD") == base
        assert not git(t, "status", "--porcelain", "-uall")
    paths = [p for p in git(root, "ls-files", "-z").split("\0") if p]
    regular = [p for p in paths if not (root / p).is_symlink() and (root / p).is_file()]
    links = [p for p in paths if (root / p).is_symlink()]
    ids = [physical(root / p)[1] for p in regular]
    print("Tracked", len(paths), "regular", len(regular),
          "logical bytes", sum((root / p).stat().st_size for p in regular), flush=True)
    for t in [control, *trees]:
        stats = measure(t, regular, links)
        matches = [a == b for a, b in zip(ids, stats.pop("cloneIds"))]
        print("Before", t.name, "shared IDs", sum(matches), stats, flush=True)
        for p in paths:
            a, b = root / p, t / p
            if a.is_symlink():
                assert b.is_symlink() and os.readlink(a) == os.readlink(b)
            elif a.is_file():
                assert not b.is_symlink() and a.stat().st_ino != b.stat().st_ino
                assert (a.stat().st_mode ^ b.stat().st_mode) & 0o111 == 0
                assert a.read_bytes() == b.read_bytes()
    # Compare a data file that the new worktrees can actually clone.
    candidates = sorted(regular, key=lambda p: (root / p).stat().st_size, reverse=True)
    path = next((p for p in candidates if (root / p).stat().st_size >= 8192
                 and all(physical(t / p) == (0, physical(root / p)[1]) for t in trees)), None)
    assert path is not None, "Need an APFS-shared regular file of at least 8 KiB"
    original = (root / path).read_bytes()
    assert physical(control / path)[0] > 0
    assert len({(t / path).stat().st_ino for t in all_trees}) == len(all_trees)
    chunks = [bytes(b ^ i for b in original[:4096]) for i in range(1, len(trees) + 1)]

    def edit(pair):
        tree, block = pair
        with (tree / path).open("r+b", buffering=0) as file:
            barrier.wait()
            written = file.write(block)
            assert written == len(block)
            os.fsync(file.fileno())
            barrier.wait()
        assert (tree / path).read_bytes() == block + original[len(block):]

    with concurrent.futures.ThreadPoolExecutor(len(trees)) as workers:
        list(workers.map(edit, zip(trees, chunks)))
    for t, key, block in zip(trees, owners, chunks):
        assert git(t, "diff", "--name-only", "-z") == path + "\0"
        assert not git(t, "diff", "--cached", "--name-only")
        resumed = workspace.assign(root, key, "prepare")
        assert resumed["status"] == "resumed" and resumed["workspace"] == str(t)
        assert (t / path).read_bytes() == block + original[4096:]
        stats = measure(t, regular, links)
        stats.pop("cloneIds")
        assert physical(t / path)[0] > 0
        print("After", t.name, stats, "changed file private bytes", physical(t / path)[0])
    verify_replacement(root, control, trees, path, original, chunks)
    assert len(workspace.listed(root)) == len(all_trees)
    print("PASS", "same 4 KiB offset in", path, "length", len(original))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Trusted local Git checkout with a file >= 8 KiB")
    args = parser.parse_args()
    if sys.platform != "darwin" or not __debug__:
        parser.error("Use macOS with Python assertions enabled")
    if any(k in os.environ for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                                     "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")):
        parser.error("Unexpected Git environment")
    os.environ.update(GIT_ALLOW_PROTOCOL="file", GIT_NO_LAZY_FETCH="1",
                      GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1")
    getattrlist = ctypes.CDLL(None, use_errno=True).getattrlist
    getattrlist.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
                            ctypes.c_size_t, ctypes.c_ulong)
    verify(snapshot(args.source.resolve(strict=True)))
