# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""AgentIsolation assigns one detached Git worktree per writing session."""
import argparse
from contextlib import contextmanager
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

IDS = {"codex": "CODEX_THREAD_ID", "claude": "CLAUDE_CODE_SESSION_ID"}
POOL = ".session-worktrees"
CLAUDE_WORKTREES = Path(".claude/worktrees")
CLAUDE_POOL = CLAUDE_WORKTREES / POOL
RESERVED = (POOL, str(CLAUDE_POOL))
RESERVED_PREFIXES = tuple(p + "/" for p in RESERVED)
LIMIT = 4
BATCH_SIZE = 128
# Empty tuples need no sibling manifest. Other roots require a committed sibling.
ARTIFACT_MANIFESTS = {
    "node_modules": (), "build": (),
    "dist": ("package.json",), ".nuxt": ("package.json",), ".output": ("package.json",),
    "target": ("Cargo.toml",),
    "vendor": ("go.mod", "go.work"),
}
# Darwin sys/fcntl.h and sys/clonefile.h. The system Python lacks O_NOFOLLOW_ANY.
O_NOFOLLOW_ANY = 0x20000000
CLONE_NOFOLLOW_ANY = 0x0008


def require(ok, why):
    if not ok:
        raise RuntimeError(why)


def git(root, *args, stdin=None, index=None):
    env = None if index is None else dict(os.environ, GIT_INDEX_FILE=str(index))
    p = subprocess.run(["git", "-C", str(root), "-c", "core.hooksPath=/dev/null",
                        "-c", "core.fsmonitor=false", *args], capture_output=True,
                       input=stdin, env=env)
    require(p.returncode == 0, os.fsdecode(p.stderr).strip() or "Git failed")
    return os.fsdecode(p.stdout).rstrip("\n")


def listed(root):
    data = git(root, "worktree", "list", "--porcelain", "-z")
    return [Path(s[9:]) for s in data.split("\0") if s.startswith("worktree ")]


def clone_blob(libc, source_fd, target_fd, path, mode, oid):
    """Only clone regular files whose bytes and executable bit match this Git blob."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | O_NOFOLLOW_ANY, dir_fd=source_fd)
    except OSError as exc:
        if exc.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EACCES):
            return False
        raise
    try:
        info = os.fstat(fd)
        permissions = (0o755, 0o700) if mode == "100755" else (0o644, 0o600)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) not in permissions:
            return False
        # Clones inherit xattrs and flags. Leave local metadata and resource forks behind.
        attrs = ctypes.create_string_buffer(256)
        count = libc.flistxattr(fd, attrs, len(attrs), 0)
        if info.st_flags or count < 0 or attrs.raw[:count] not in (b"", b"com.apple.provenance\0"):
            return False
        digest = hashlib.new("sha1" if len(oid) == 40 else "sha256")
        digest.update(f"blob {info.st_size}\0".encode())
        # A short final read is sufficient for the common small-file case.
        block = min(max(info.st_size + 1, 8192), 1024 * 1024)
        while chunk := os.read(fd, block):
            digest.update(chunk)
            if len(chunk) < block:
                break
        if digest.hexdigest() != oid:
            return False
        # Clone the same open inode even if the source path was replaced.
        if libc.fclonefileat(fd, target_fd, path, CLONE_NOFOLLOW_ANY) != 0:
            error = ctypes.get_errno()
            raise OSError(error, "APFS clone failed: " + os.strerror(error), os.fsdecode(path))
        return True
    finally:
        os.close(fd)


def materialize(primary, stage, index, base):
    """Prepare a clean checkout and independent index without writing the user's index."""
    def staged(*args, stdin=None):
        return git(stage, f"--git-dir={primary / '.git'}", f"--work-tree={stage}",
                   "-c", "core.splitIndex=false", "-c", "core.sparseCheckout=false",
                   *args, stdin=stdin, index=index)

    staged("read-tree", base)
    paths = {}
    for entry in staged("ls-files", "--stage", "-z").split("\0"):
        if entry:
            fields, path = entry.split("\t", 1)
            mode, oid, _ = fields.split()
            require(path not in RESERVED and not path.startswith(RESERVED_PREFIXES),
                    "Reserved path in base tree")
            paths[path] = (mode, oid)
    # Git owns symlinks, submodules and content transformations such as LFS and EOL.
    names = b"".join(os.fsencode(path) + b"\0" for path in paths)
    attrs = staged("check-attr", "--cached", "-z", "--stdin", "filter", "ident",
                   "working-tree-encoding", "eol", stdin=names).split("\0")
    convert = {attrs[i] for i in range(0, len(attrs) - 1, 3)
               if attrs[i + 2] not in ("unspecified", "unset")}
    libc = ctypes.CDLL(None, use_errno=True)
    libc.flistxattr.argtypes = (ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int)
    libc.flistxattr.restype = ctypes.c_ssize_t
    libc.fclonefileat.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
    # Prepare each directory once. Workers only create independent regular files.
    for parent in {p.rpartition("/")[0] for p, (mode, _) in paths.items()
                   if mode in ("100644", "100755") and "/" in p}:
        (stage / parent).mkdir(parents=True, exist_ok=True)

    cargo = any(p == "Cargo.toml" or p.endswith("/Cargo.toml") for p in paths)

    def batch(entries):
        checkout = []
        for path, (mode, oid) in entries:
            name = os.fsencode(path)
            if (mode not in ("100644", "100755") or path in convert or
                    not clone_blob(libc, source_fd, target_fd, name, mode, oid)):
                checkout.append(name + b"\0")
            elif cargo and path.endswith(".rs"):
                # clonefile preserves mtimes. Give local Rust sources checkout times
                # so Cargo rechecks binaries that can embed CARGO_MANIFEST_DIR.
                os.utime(name, dir_fd=target_fd, follow_symlinks=False)
        return checkout

    # Pin both roots once per preparation, avoiding repeated resolution of
    # absolute paths. O_NOFOLLOW_ANY still protects every relative component.
    with directory_fd(primary) as source_fd, directory_fd(stage) as target_fd:
        entries = list(paths.items())
        if len(entries) <= BATCH_SIZE:
            checkout = batch(entries)
        else:
            from concurrent.futures import ThreadPoolExecutor
            chunks = (entries[i:i + BATCH_SIZE] for i in range(0, len(entries), BATCH_SIZE))
            with ThreadPoolExecutor(max_workers=2) as workers:
                checkout = [p for group in workers.map(batch, chunks) for p in group]
    if checkout:
        staged("checkout-index", "--stdin", "-z", stdin=b"".join(checkout))
    # A fresh index has no cached stat data. Git rechecks the private copies against
    # HEAD here, including files that may have changed while the source was read.
    # With no cached stat data a speculative preload would scan the paths twice.
    staged("-c", "core.preloadIndex=false", "update-index", "--refresh")
    return {"method": "clonefile", "cloned": len(paths) - len(checkout),
            "fromGit": len(checkout)}


@contextmanager
def directory_fd(path):
    guard = O_NOFOLLOW_ANY if sys.platform == "darwin" else os.O_NOFOLLOW
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | guard)
    try:
        yield fd
    finally:
        os.close(fd)


@contextmanager
def outside_registry(lock):
    """Release only during private preparation or while waiting for the same owner."""
    fcntl.flock(lock, fcntl.LOCK_UN)
    try:
        yield
    finally:
        fcntl.flock(lock, fcntl.LOCK_EX)


def pending(pool, dest, lock):
    """Count live reservations under the registry lock. Crashes release their flock."""
    count = 0
    for path in pool.glob(".prepare-*-*"):
        with directory_fd(path) as fd:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if path.name.startswith(f".prepare-{dest.name}-"):
                    # Never wait on an owner that needs this same lock to publish.
                    with outside_registry(lock):
                        fcntl.flock(fd, fcntl.LOCK_EX)
                    return None  # Re-check ownership and state after waking up.
                count += 1
    return count


def elapsed(start):
    return round((time.monotonic() - start) * 1000, 2)


def artifact_roots(primary, stage):
    """Consider only fully ignored directories alongside the committed checkout."""
    names = git(primary, "--no-optional-locks", "ls-files", "--others", "--ignored",
                "--exclude-standard", "--directory", "-z")
    roots = []
    for name in names.split("\0"):
        if not name.endswith("/"):
            continue
        path = Path(name)
        if (POOL in path.parts or ".git" in path.parts or not path.parts
                or path.is_relative_to(CLAUDE_WORKTREES)):
            continue
        manifests = ARTIFACT_MANIFESTS.get(path.name)
        if manifests is None:
            continue
        parent = stage / path.parent
        # A tracked file or directory always wins. Never create untracked parents.
        if (parent.resolve() != parent or not parent.is_dir()
                or os.path.lexists(stage / path)):
            continue
        if manifests and not any(not (parent / m).is_symlink() and (parent / m).is_file()
                                 for m in manifests):
            continue
        roots.append(str(path))
    return roots


def clone_artifacts(primary, stage, index):
    """Clone ignored dependencies and build outputs before worktree publication."""
    roots = artifact_roots(primary, stage)
    report = {"paths": roots, "files": 0, "symlinks": 0}
    if not roots:
        return report
    from concurrent.futures import ThreadPoolExecutor

    clone = ctypes.CDLL(None, use_errno=True).clonefileat
    clone.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p,
                      ctypes.c_uint32)
    tasks = []
    links = []

    def copy_tree(rel, split=False):
        count = 0
        pending_links = []
        with directory_fd(primary / rel) as src:
            target = stage / rel
            with directory_fd(target.parent) as parent:
                os.mkdir(target.name, mode=0o700, dir_fd=parent)
            with directory_fd(target) as dst, os.scandir(src) as entries:
                for item in entries:
                    name = item.name
                    key = name.casefold()
                    require(key not in (".git", POOL, ".env", ".ssh", ".aws", ".npmrc",
                                        ".credentials", ".netrc", ".pypirc")
                            and not key.startswith(".env.")
                            and not key.endswith((".pem", ".p12", ".key", ".pfx")),
                            "Refusing sensitive entry in " + rel)
                    if item.is_file(follow_symlinks=False):
                        encoded = os.fsencode(name)
                        if clone(src, encoded, dst, encoded, CLONE_NOFOLLOW_ANY):
                            error = ctypes.get_errno()
                            raise OSError(error, "Artifact clone failed: " + os.strerror(error),
                                          rel + "/" + name)
                        count += 1
                    elif item.is_dir(follow_symlinks=False):
                        child = rel + "/" + name
                        # Split the package store as well as ordinary npm packages.
                        if split and name != ".pnpm":
                            tasks.append(workers.submit(copy_tree, child))
                        else:
                            files, symlinks = copy_tree(child, split and name == ".pnpm")
                            count += files
                            pending_links.extend(symlinks)
                    elif item.is_symlink():
                        link = os.readlink(name, dir_fd=src)
                        require(not os.path.isabs(link) and
                                os.path.normpath(os.path.join(rel, link)).split("/")[0] != "..",
                                "External artifact symlink in " + rel)
                        os.symlink(link, name, dir_fd=dst)
                        pending_links.append(target / name)
                    else:
                        raise RuntimeError("Unsupported artifact entry in " + rel)
        return count, pending_links

    with ThreadPoolExecutor(max_workers=4) as workers:
        for root in roots:
            if Path(root).name == "node_modules":
                count, targets = copy_tree(root, split=True)
                report["files"] += count
                links.extend(targets)
            else:
                tasks.append(workers.submit(copy_tree, root))
        for task in tasks:
            count, targets = task.result()
            report["files"] += count
            links.extend(targets)

    # Workspace dependencies may point to a sibling package. Validate after every
    # directory has arrived so cross-package links resolve inside the new tree.
    for path in links:
        require(path.resolve(strict=True).is_relative_to(stage),
                "Artifact symlink leaves the checkout: " + str(path.relative_to(stage)))
    report["symlinks"] = len(links)
    others = git(stage, f"--git-dir={primary / '.git'}", f"--work-tree={stage}",
                 "ls-files", "--others", "--exclude-standard", "--directory", "-z", index=index)
    require(not others, "Artifacts are not ignored in the committed checkout")
    return report


def add_worktree(primary, dest, base, lock, timing):
    if sys.platform != "darwin":
        start = time.monotonic()
        git(primary, "worktree", "add", "--quiet", "--detach", str(dest), base)
        timing["registration"] = elapsed(start)
        return {"method": "git"}
    # Both hosts reserve slots in one registry, even when their destinations differ.
    pool = primary / POOL
    with tempfile.TemporaryDirectory(dir=pool, prefix=f".prepare-{dest.name}-") as tmp:
        stage = Path(tmp) / "tree"
        stage.mkdir()
        index = Path(tmp) / "index"
        with directory_fd(tmp) as reservation:
            fcntl.flock(reservation, fcntl.LOCK_EX)
            with outside_registry(lock):
                start = time.monotonic()
                storage = materialize(primary, stage, index, base)
                timing["preparation"] = elapsed(start)
                start = time.monotonic()
                storage["artifacts"] = clone_artifacts(primary, stage, index)
                timing["artifacts"] = elapsed(start)
                wait = time.monotonic()
            timing["publishWait"] = elapsed(wait)
        # An unrelated Git process could have changed the checkout while we worked.
        require(stage.resolve() == stage, "Workspace path changed")
        check_pool(primary, dest.parent)
        require(not os.path.lexists(dest) and not os.path.lexists(pool / (dest.name + ".json")),
                "Workspace appeared during preparation")
        trees = listed(primary)
        require(dest not in trees and len(trees) - 1 < LIMIT, "Worktree unavailable")
        require(git(primary, "rev-parse", "--verify", "HEAD^{commit}") == base,
                "Source HEAD changed during preparation")
        start = time.monotonic()
        git(primary, "worktree", "add", "--quiet", "--detach", "--no-checkout", str(dest), base)
        target = Path(git(dest, "rev-parse", "--path-format=absolute", "--git-path", "index"))
        require(target.parent.parent == primary / ".git/worktrees"
                and not target.exists() and not target.is_symlink(), "Unexpected worktree index")
        for child in stage.iterdir():
            path = dest / child.name
            require(not os.path.lexists(path), "Unexpected file in new worktree")
            child.rename(path)
        index.rename(target)
        timing["registration"] = elapsed(start)
        return storage


def python_dependencies(root, inputs):
    if "uv.lock" in inputs:
        require("pyproject.toml" in inputs, "uv.lock requires pyproject.toml")
        return "uv.lock"
    if "requirements.txt" in inputs:
        return "requirements.txt"
    if "pyproject.toml" in inputs:
        require(sys.version_info >= (3, 11), "Run prepare with Python 3.11+ to read pyproject.toml")
        import tomllib

        project = tomllib.loads((root / "pyproject.toml").read_text()).get("project", {})
        require(isinstance(project, dict), "Invalid pyproject.toml project table")
        if project.get("dependencies"):
            return "pyproject.toml"
    return None


def create_venv(root, stage, inputs):
    uv = shutil.which("uv")
    require(uv, "Python worktrees require uv on PATH")
    source = python_dependencies(root, inputs)
    # A caller may itself run under uv run. Never inherit its install target.
    allowed = {"UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR", "UV_OFFLINE", "UV_FIND_LINKS",
               "UV_NO_INDEX", "UV_INDEX", "UV_DEFAULT_INDEX", "UV_INDEX_URL",
               "UV_EXTRA_INDEX_URL"}
    env = {k: v for k, v in os.environ.items() if (not k.startswith("UV_") or k in allowed)
           and k not in ("VIRTUAL_ENV", "CONDA_PREFIX", "PYTHONHOME", "PYTHONPATH")}
    env.setdefault("UV_OFFLINE", "1")
    env["UV_PROJECT_ENVIRONMENT"] = str(stage)

    def run(*args):
        cmd = [os.path.abspath(uv), "--no-config", "--no-python-downloads", *args]
        proc = subprocess.run(cmd, cwd=root, env=env, capture_output=True)
        # Index URLs and credentials can appear in uv diagnostics.
        require(proc.returncode == 0, "uv " + args[0] + " failed. Check the installed "
                "Python version, lockfile and cached wheels. Retry prepare in " + str(root))

    args = ["venv", "--relocatable", "--prompt", ".venv"]
    if "pyproject.toml" not in inputs:
        args.append("--no-project")
    if ".python-version" in inputs:
        version = (root / ".python-version").read_text().strip()
        require(version and "/" not in version and "\n" not in version,
                "Expected one Python version in .python-version")
        args.extend(["--python", version])
    run(*args, str(stage))
    options = ["--link-mode", "clone", "--no-build", "--no-editable"]
    if source == "uv.lock":
        run("sync", "--locked", "--no-install-local", *options)
    elif source:
        run("pip", "install", "--python", str(stage / "bin/python"), *options, "-r", source)
    require(stage.resolve() == stage and (stage / "bin/python").is_file()
            and "relocatable = true" in (stage / "pyvenv.cfg").read_text().splitlines(),
            "uv did not create a relocatable environment")
    return source


def prepare_python(root):
    """Publish a private environment once, even if two callers resume together."""
    manifests = ("uv.lock", "pyproject.toml", "requirements.txt", ".python-version")
    inputs = {name for name in manifests if os.path.lexists(root / name)}
    if not inputs and not any(path.is_file() for path in root.glob("*.py")):
        return None

    target = root / ".venv"
    result = {"path": str(target), "interpreter": str(target / "bin/python")}
    with directory_fd(root) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        require(root.resolve() == root, "Workspace path changed")
        require(not git(root, "ls-files", "--", ".venv"), "Refusing a tracked .venv")
        if os.path.lexists(target):
            require(target.resolve() == target and (target / "pyvenv.cfg").is_file()
                    and not (target / "pyvenv.cfg").is_symlink()
                    and not (target / "bin").is_symlink() and not (target / "lib").is_symlink()
                    and (target / "bin/python").is_file(), "Unsafe or incomplete .venv")
            return {**result, "status": "reused"}

        for name in inputs:
            require(not (root / name).is_symlink() and (root / name).is_file(),
                    "Expected a regular file for " + name)
        with tempfile.TemporaryDirectory(dir=root, prefix=".prepare-python-") as tmp:
            stage = Path(tmp) / ".venv"
            source = create_venv(root, stage, inputs)
            require(root.resolve() == root and not os.path.lexists(target),
                    "Workspace or .venv changed during setup")
            stage.rename(target)
        return {**result, "status": "created", "dependencies": source}


def desktop_socket(url):
    match = re.fullmatch(r"ws\+unix://localhost(/[^:?#]+):/rpc", url)
    require(match, "Expected a local Codex app-server Unix socket")
    path = Path(match[1])
    # Codex can publish a short socket path as a symlink into its private daemon directory.
    target = path.resolve(strict=True)
    require(target.is_socket(), "Invalid app-server socket")
    for entry in (path, target):
        directory = entry.parent.stat()
        require(directory.st_uid == os.getuid() == entry.lstat().st_uid
                and not directory.st_mode & 0o077, "Use a private app-server directory")
    return str(target)


def update_cwd(ws, sid, primary, workspace):
    """Change only this loaded thread. A settings acknowledgement can precede readback."""
    deadline = time.monotonic() + 6
    seq = 0

    def call(method, **params):
        nonlocal seq
        require(time.monotonic() < deadline, "Timed out waiting for " + method)
        seq += 1
        ws.send(json.dumps({"id": seq, "method": method, "params": params}))
        while True:
            remaining = deadline - time.monotonic()
            require(remaining > 0, "Timed out waiting for " + method)
            reply = json.loads(ws.recv(timeout=remaining))
            if "method" in reply or reply.get("id") != seq:
                continue
            require("result" in reply, "App-server rejected " + method)
            return reply["result"]

    call("initialize", clientInfo={"name": "workspace_isolation", "version": "1.0"},
         capabilities={"experimentalApi": True})
    ws.send(json.dumps({"method": "initialized", "params": {}}))

    def in_workspace():
        thread = call("thread/read", threadId=sid, includeTurns=False)["thread"]
        require(thread["id"] == sid and thread["status"]["type"] in ("active", "idle"),
                "Thread is not loaded on the shared app-server")
        envs = thread.get("environments") or []
        require(len(envs) == 1 and envs[0]["environmentId"] == "local",
                "Expected a single local Codex environment")
        roots = [Path(item["cwd"]) for item in (thread, envs[0])]
        require(all(root.is_absolute() and root.resolve() in (primary, workspace) for root in roots),
                "Thread is attached to a different workspace")
        return all(root.resolve() == workspace for root in roots)

    selected = in_workspace()
    root = str(workspace)
    if not selected:
        call("thread/settings/update", threadId=sid, cwd=root)
        while not in_workspace():
            require(time.monotonic() < deadline, "Could not verify the new thread cwd")
            time.sleep(0.05)

    # Review also tracks worktree attachments. Adding the same identity is idempotent
    # and repairs an interrupted run that changed cwd but didn't register the tree.
    payload = {"hostId": "local", "managed": False, "root": root, "workspaceRoot": root}
    result = call("thread/attachment/add", threadId=sid, attachmentType="worktree",
                  identityKey=root, payload=payload)
    attachment = result["attachment"]
    require(result["outcome"] in ("created", "existing")
            and attachment["attachmentType"] == "worktree"
            and attachment["identityKey"] == root
            and all(attachment["payload"].get(k) == v for k, v in payload.items()),
            "Desktop returned a different worktree attachment")
    return "already-selected" if selected else "updated"


def route_codex(sid, primary, workspace):
    url = os.getenv("CODEX_APP_SERVER_WS_URL")
    if not url:
        return "not-configured"
    path = desktop_socket(url)
    try:
        from websockets.exceptions import WebSocketException
        from websockets.sync.client import unix_connect
    except ImportError as error:
        raise RuntimeError("Install the Desktop requirements in the helper's Python environment") from error
    try:
        with unix_connect(path, "ws://localhost/rpc", proxy=None, compression=None,
                          open_timeout=3, close_timeout=1) as ws:
            return update_cwd(ws, sid, primary, workspace)
    except (WebSocketException, TimeoutError) as error:
        raise RuntimeError("Shared Codex app-server connection failed or timed out") from error


def check_pool(primary, pool):
    require(pool.resolve() == pool and not pool.is_symlink(), "Unsafe workspace path")
    if pool == primary / CLAUDE_POOL:
        for parent in (pool.parent, pool.parent.parent):
            require(not os.path.lexists(parent / ".git"), "Nested repository in workspace path")
    if pool.exists():
        marker = pool / ".gitignore"
        require(marker.is_file() and not marker.is_symlink() and marker.read_bytes() == b"*\n"
                and not os.path.lexists(pool / ".git"), "Unknown workspace directory")


def assign(here, owner, mode, *, host="codex"):
    require(host in IDS, "Unknown host")
    require(mode in ("locate", "prepare"), "Invalid workspace operation")
    require(re.fullmatch(r"[0-9a-f]{64}", owner), "Invalid workspace owner")
    primary = listed(here)[0].resolve()
    require((primary / ".git").is_dir(), "Expected a primary checkout")
    pool = primary / POOL
    key = owner[:20]
    state = pool / (key + ".json")
    target = primary / CLAUDE_POOL if host == "claude" else pool

    timing = {}
    with directory_fd(primary) as lock:
        start = time.monotonic()
        fcntl.flock(lock, fcntl.LOCK_EX)
        timing["registryWait"] = elapsed(start)
        while True:
            check_pool(primary, pool)
            require(not state.is_symlink() and (not state.exists() or state.is_file()),
                    "Unsafe workspace path")
            new = not state.exists()
            dest = target / key
            if not new:
                # A live session keeps its original assignment. Never move or duplicate it.
                data = json.loads(state.read_text())
                require(data["owner"] == owner and data["path"] in (str(dest), str(pool / key)),
                        "Ownership mismatch")
                dest = Path(data["path"])
            require(here in (primary, dest), "Another worktree is already selected")
            if dest.parent != pool:
                check_pool(primary, dest.parent)
            require(not dest.is_symlink(), "Unsafe workspace path")
            reserved = pending(pool, dest, lock) if new and pool.exists() else 0
            if reserved is not None:
                break
        trees = listed(primary)
        roots = [pool] if dest.parent == pool else [pool, dest.parent]
        require(not git(primary, "ls-files", "--", *roots), "Reserved path is tracked")
        if new:
            require(dest not in trees and not dest.exists(), "Unowned checkout, refusing reuse")
            if mode == "locate":
                return {"workspace": None, "status": "read-only"}
            require(len(trees) - 1 + reserved < LIMIT, "Four worktrees in use, no automatic reassignment")
            base = git(primary, "rev-parse", "--verify", "HEAD^{commit}")
            for root in roots:
                if not root.exists():
                    root.mkdir(mode=0o700, parents=True)
                    with (root / ".gitignore").open("x") as f:
                        f.write("*\n")
            git(primary, "check-ignore", "--", str(dest))
            storage = add_worktree(primary, dest, base, lock, timing)
            data = {"owner": owner, "base": base, "path": str(dest), "storage": storage}

        require(dest in listed(primary) and dest.is_dir(), "Missing session worktree")
        require(Path(git(dest, "rev-parse", "--show-toplevel")).resolve() == dest,
                "Unexpected checkout root")
        require(git(dest, "rev-parse", "--path-format=absolute", "--git-common-dir") ==
                git(primary, "rev-parse", "--path-format=absolute", "--git-common-dir"),
                "Wrong repository")
        require(git(dest, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD",
                "Expected detached HEAD")
        require(git(dest, "rev-parse", "HEAD") == data["base"], "Unexpected HEAD change")
        if new:
            with state.open("x") as f:
                json.dump(data, f)
        result = {"workspace": str(dest), "base": data["base"],
                  "status": "created" if new else "resumed"}
        if host == "claude" and mode == "prepare" and here != dest:
            # Claude must enter by path before any shell cd to switch its Changes panel.
            result["next"] = {"tool": "EnterWorktree", "input": {"path": str(dest)}}
        if "storage" in data:
            result["storage"] = data["storage"]
        result["timingMs"] = timing
    # Dependency resolution must not hold the repository-wide registration lock.
    if mode == "prepare":
        start = time.monotonic()
        python = prepare_python(dest)
        if python is not None:
            result["python"] = python
            timing["python"] = elapsed(start)
    return result


def resolve(host, mode):
    start = time.monotonic()
    sid = os.getenv(IDS[host], "")
    require(re.fullmatch(r"[A-Za-z0-9_-]{6,128}", sid), "Missing or invalid session ID")
    require(not any(os.getenv(k) for k in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                                           "GIT_COMMON_DIR")), "Unexpected Git environment")
    owner = hashlib.sha256((host + "/" + sid).encode()).hexdigest()
    here = Path(git(".", "rev-parse", "--show-toplevel")).resolve()
    result = assign(here, owner, mode, host=host)
    # Other sessions can allocate while this thread waits for the Desktop server.
    if host == "codex" and mode == "prepare":
        dest = Path(result["workspace"])
        connect = time.monotonic()
        result["desktop"] = route_codex(sid, dest.parent.parent, dest)
        result["timingMs"]["desktop"] = elapsed(connect)
    if "timingMs" in result:
        result["timingMs"]["total"] = elapsed(start)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("host", choices=IDS)
    parser.add_argument("mode", choices=("prepare", "locate"))
    args = parser.parse_args()
    try:
        print(json.dumps(resolve(args.host, args.mode)))
    except (OSError, RuntimeError, ValueError, KeyError, IndexError, TypeError) as error:
        print("Workspace isolation stopped:", error, file=sys.stderr)
        sys.exit(1)
