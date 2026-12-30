# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""Install or remove the current user's macOS Desktop socket configuration."""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import time

HOME = Path.home()
CLI = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
AGENTS = HOME / "Library/LaunchAgents"
DIRECTORY = HOME / ".local/share/workspace-isolation"
SOCKET = DIRECTORY / "desktop.sock"
KEY = "CODEX_APP_SERVER_WS_URL"
URL = f"ws+unix://localhost{SOCKET}:/rpc"
DOMAIN = f"gui/{os.getuid()}"
SERVER = "local.workspace-isolation.app-server"
EXPORT = "local.workspace-isolation.desktop"


def jobs():
    # Keep the stock app-server supervised by launchd. No Python runtime at login.
    server = {
        "Label": SERVER, "RunAtLoad": True, "KeepAlive": True, "ThrottleInterval": 10,
        "ProgramArguments": [str(CLI), "-c", "features.code_mode_host=true", "-c",
                             f"shell_environment_policy.set.{KEY}={json.dumps(URL)}",
                             "app-server", "--listen", f"unix://{SOCKET}"],
        "WorkingDirectory": str(HOME),
        "EnvironmentVariables": {"PATH": f"{HOME}/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"},
        "LimitLoadToSessionType": "Aqua",
    }
    # Publish only when the socket is ready. Respect an existing user override.
    publish = {
        "Label": EXPORT, "RunAtLoad": True, "LimitLoadToSessionType": "Aqua",
        "ProgramArguments": ["/bin/zsh", "-f", "-c", """
for attempt in {1..100}; do
    if [[ -S "$1" && -x "$4" ]]; then
        current=$(/bin/launchctl getenv "$2")
        [[ -z "$current" || "$current" == "$3" ]] || exit 2
        exec /bin/launchctl setenv "$2" "$3"
    fi
    /bin/sleep 0.2
done
exit 1
""", EXPORT, str(SOCKET), KEY, URL, str(CLI)],
    }
    return [server, publish]


def ctl(*args, check=True):
    return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True,
                          check=check, timeout=20)


def exported():
    return ctl("getenv", KEY, check=False).stdout.strip()


def filename(job):
    return AGENTS / (job["Label"] + ".plist")


def loaded(job):
    return ctl("print", DOMAIN + "/" + job["Label"], check=False).returncode == 0


def verify_path(job):
    path = filename(job)
    if path.is_symlink() or (path.exists() and plistlib.loads(path.read_bytes()) != job):
        raise RuntimeError(f"Refusing to replace a different job at {path}")
    if loaded(job) and not path.exists():
        raise RuntimeError(f"Another job already uses {job['Label']}")


def wait_for(test, message):
    end = time.monotonic() + 24
    while not test():
        if time.monotonic() >= end:
            raise RuntimeError(message)
        time.sleep(0.2)


def install():
    if not os.access(CLI, os.X_OK):
        raise RuntimeError("Bundled Codex CLI unavailable")
    ctl("print", DOMAIN)
    DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    if DIRECTORY.is_symlink() or DIRECTORY.stat().st_uid != os.getuid() or DIRECTORY.stat().st_mode & 0o077:
        raise RuntimeError("The socket directory must be private and user-owned")
    if exported() not in ("", URL):
        raise RuntimeError("The GUI session already uses a different app-server")
    server, publish = jobs()
    for job in (server, publish):
        verify_path(job)
    if not loaded(server) and SOCKET.is_socket():
        raise RuntimeError("The requested socket is already in use")
    AGENTS.mkdir(parents=True, exist_ok=True)
    created, started = [], []
    previous = exported()
    try:
        for job in (server, publish):
            path = filename(job)
            if not path.exists():
                with path.open("xb") as f:
                    created.append(path)
                    plistlib.dump(job, f)
            if not loaded(job):
                ctl("bootstrap", DOMAIN, str(path))
                started.append(job)
            elif job == publish and exported() != URL:
                ctl("kickstart", DOMAIN + "/" + EXPORT)
            if job == server:
                wait_for(SOCKET.is_socket, "App-server failed to start")
            else:
                wait_for(lambda: exported() == URL, "Could not publish the Desktop socket")
    except BaseException:
        for job in reversed(started):
            ctl("bootout", DOMAIN + "/" + job["Label"], check=False)
        if not previous and exported() == URL:
            ctl("unsetenv", KEY)
        for path in created:
            path.unlink(missing_ok=True)
        raise
    print("Desktop socket configured", SOCKET)


def uninstall():
    for job in jobs():
        verify_path(job)
    for job in reversed(jobs()):
        path = filename(job)
        if not path.exists():
            continue
        if job["Label"] == SERVER and exported() == URL:
            ctl("unsetenv", KEY)
        if loaded(job):
            ctl("bootout", DOMAIN + "/" + job["Label"])
        path.unlink()
    print("Removed the workspace isolation jobs")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["install", "uninstall"])
    args = parser.parse_args()
    if sys.platform != "darwin" or os.getuid() == 0:
        sys.exit("Run as the macOS user who owns the Dock session")
    try:
        (install if args.action == "install" else uninstall)()
    except subprocess.CalledProcessError as error:
        sys.exit(error.stderr.strip() or f"launchctl failed ({error.returncode})")
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        sys.exit(str(error))
