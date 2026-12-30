# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""Exercise installation without changing the user's launchd session."""
from contextlib import ExitStack, redirect_stdout
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import dock


class DockTest(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(redirect_stdout(io.StringIO()))
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        directory = root / "private"
        path = directory / "test.sock"
        stack.enter_context(patch.multiple(
            dock, CLI=Path(sys.executable), AGENTS=root / "jobs", DIRECTORY=directory,
            SOCKET=path, URL=f"ws+unix://localhost{path}:/rpc"))
        self.socket = stack.enter_context(socket.socket(socket.AF_UNIX))
        self.loaded = set()
        self.address = ""
        self.fail_publish = False
        # Never issue real launchctl commands, including from error handlers.
        stack.enter_context(patch("dock.ctl", side_effect=self.launchctl))

    def launchctl(self, action, *args, check=True):
        code, output = 0, ""
        if action == "print":
            code = int(args[0] != dock.DOMAIN and args[0].split("/")[-1] not in self.loaded)
        elif action == "getenv":
            output = self.address
        elif action == "unsetenv":
            self.address = ""
        elif action == "bootstrap":
            label = Path(args[1]).stem
            if label == dock.SERVER:
                self.socket.bind(str(dock.SOCKET))
            elif self.fail_publish:
                raise subprocess.CalledProcessError(1, "bootstrap")
            else:
                self.address = dock.URL
            self.loaded.add(label)
        elif action == "bootout":
            self.loaded.remove(args[0].split("/")[-1])
        else:
            raise AssertionError(action)
        return subprocess.CompletedProcess(args, code, output)

    def test_login_jobs_share_one_private_endpoint(self):
        server, publish = dock.jobs()
        args = server["ProgramArguments"]
        self.assertEqual(args[0], str(dock.CLI))
        self.assertEqual(args[-3:], ["app-server", "--listen", f"unix://{dock.SOCKET}"])
        self.assertIn(f"shell_environment_policy.set.{dock.KEY}={json.dumps(dock.URL)}", args)
        self.assertEqual(publish["ProgramArguments"][-4:],
                         [str(dock.SOCKET), dock.KEY, dock.URL, str(dock.CLI)])
        self.assertTrue(server["KeepAlive"])
        self.assertFalse(publish.get("KeepAlive"))

    def test_install_twice_then_uninstall(self):
        dock.install()
        dock.install()
        self.assertEqual(self.address, dock.URL)
        self.assertEqual(self.loaded, {dock.SERVER, dock.EXPORT})
        dock.uninstall()
        self.assertFalse(self.loaded)
        self.assertFalse(self.address)
        self.assertFalse(list(dock.AGENTS.iterdir()))

    def test_user_override_is_preserved(self):
        self.address = "custom"
        with self.assertRaisesRegex(RuntimeError, "different app-server"):
            dock.install()
        self.assertFalse(self.loaded)
        self.assertEqual(self.address, "custom")

    def test_publish_failure_rolls_back_only_new_jobs(self):
        self.fail_publish = True
        with self.assertRaises(subprocess.CalledProcessError):
            dock.install()
        self.assertFalse(list(dock.AGENTS.iterdir()))
        self.assertFalse(self.loaded)
        self.assertFalse(self.address)

    def test_uninstall_preserves_external_changes(self):
        dock.install()
        path = dock.filename(dock.jobs()[1])
        path.write_bytes(dock.plistlib.dumps({"Label": "unrelated"}))
        with self.assertRaisesRegex(RuntimeError, "different job"):
            dock.uninstall()
        self.assertEqual(self.loaded, {dock.SERVER, dock.EXPORT})
        self.assertEqual(self.address, dock.URL)
