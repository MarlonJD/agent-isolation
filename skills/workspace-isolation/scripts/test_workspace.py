# SPDX-FileCopyrightText: 2026 Burak Karahan
# SPDX-License-Identifier: GPL-3.0-only

"""Exercise Desktop routing without touching a real user profile or repository."""
from collections import deque
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

import workspace


PRIMARY = Path("/project").resolve()
TREE = PRIMARY / ".session-worktrees" / "fixture"


def snapshot(cwd, env=None):
    return {"thread": {"id": "test", "status": {"type": "active"}, "cwd": str(cwd),
                       "environments": [{"environmentId": "local", "cwd": str(env or cwd)}]}}


class FakeSocket:
    def __init__(self, *reads, reject_update=False):
        self.reads = iter(reads)
        self.reject_update = reject_update
        self.messages = deque()
        self.writes = []
        self.attachments = []

    def send(self, payload):
        msg = json.loads(payload)
        method = msg["method"]
        if method == "initialized":
            return
        result = {}
        if method == "thread/read":
            result = next(self.reads)
        elif method == "thread/attachment/add":
            params = msg["params"]
            result = {"outcome": "existing" if params in self.attachments else "created",
                      "attachment": params}
            self.attachments.append(params)
            self.messages.append({"method": "thread/attachment/updated", "params": {}})
        elif method == "thread/settings/update":
            self.writes.append(msg["params"])
            if self.reject_update:
                self.messages.append({"id": msg["id"], "error": {"code": -32600}})
                return
            self.messages.append({"method": "thread/settings/updated", "params": {}})
        elif method != "initialize":
            raise AssertionError(method)
        self.messages.append({"id": msg["id"], "result": result})

    def recv(self, timeout):
        return json.dumps(self.messages.popleft())


class DesktopTest(unittest.TestCase):
    def test_waits_for_both_paths_and_updates_only_once(self):
        ws = FakeSocket(snapshot(PRIMARY), snapshot(PRIMARY, TREE),
                        snapshot(TREE, PRIMARY), snapshot(TREE))
        self.assertEqual(workspace.update_cwd(ws, "test", PRIMARY, TREE), "updated")
        self.assertEqual(ws.writes, [{"threadId": "test", "cwd": str(TREE)}])
        self.assertEqual(ws.attachments, [{
            "threadId": "test", "attachmentType": "worktree", "identityKey": str(TREE),
            "payload": {"hostId": "local", "managed": False, "root": str(TREE),
                        "workspaceRoot": str(TREE)}}])

    def test_resume_is_idempotent(self):
        ws = FakeSocket(snapshot(TREE), snapshot(TREE))
        self.assertEqual(workspace.update_cwd(ws, "test", PRIMARY, TREE), "already-selected")
        self.assertEqual(workspace.update_cwd(ws, "test", PRIMARY, TREE), "already-selected")
        self.assertFalse(ws.writes)
        self.assertEqual(len(ws.attachments), 2)
        self.assertEqual(ws.attachments[0], ws.attachments[1])

    def test_retry_repairs_missing_attachment_without_writing_settings(self):
        ws = FakeSocket(snapshot(TREE))
        self.assertEqual(workspace.update_cwd(ws, "test", PRIMARY, TREE), "already-selected")
        self.assertFalse(ws.writes)
        self.assertEqual([a["identityKey"] for a in ws.attachments], [str(TREE)])

    def test_conflicting_attachment_stops_routing(self):
        ws = FakeSocket(snapshot(TREE))
        receive = ws.recv

        def conflicting_reply(timeout):
            reply = json.loads(receive(timeout))
            if "attachment" in reply.get("result", {}):
                reply["result"]["attachment"]["payload"]["workspaceRoot"] = str(PRIMARY)
            return json.dumps(reply)

        ws.recv = conflicting_reply
        with self.assertRaisesRegex(RuntimeError, "different worktree attachment"):
            workspace.update_cwd(ws, "test", PRIMARY, TREE)
        self.assertFalse(ws.writes)

    def test_settings_rejection_stops_routing(self):
        ws = FakeSocket(snapshot(PRIMARY), reject_update=True)
        with self.assertRaisesRegex(RuntimeError, "rejected thread/settings/update"):
            workspace.update_cwd(ws, "test", PRIMARY, TREE)
        self.assertEqual(len(ws.writes), 1)
        self.assertFalse(ws.attachments)

    def test_stale_readback_cannot_report_success(self):
        ws = FakeSocket(snapshot(PRIMARY), snapshot(PRIMARY, TREE))
        with patch("workspace.time") as clock:
            clock.monotonic.return_value = 0

            def expire(_):
                clock.monotonic.return_value = 10

            clock.sleep.side_effect = expire
            with self.assertRaisesRegex(RuntimeError, "Timed out waiting for thread/read"):
                workspace.update_cwd(ws, "test", PRIMARY, TREE)
        self.assertEqual(len(ws.writes), 1)

    def test_rejects_unrelated_or_ambiguous_threads_before_update(self):
        for change in ({"id": "other"}, {"status": {"type": "notLoaded"}},
                       {"cwd": "/elsewhere"}, {"environments": []},
                       {"environments": [{"environmentId": "remote", "cwd": str(PRIMARY)}]},
                       {"environments": [{"environmentId": "local", "cwd": "/elsewhere"}]}):
            with self.subTest(change=change):
                result = snapshot(PRIMARY)
                result["thread"].update(change)
                ws = FakeSocket(result)
                with self.assertRaises(RuntimeError):
                    workspace.update_cwd(ws, "test", PRIMARY, TREE)
                self.assertFalse(ws.writes)
                self.assertFalse(ws.attachments)

    def test_no_endpoint_keeps_path_only_mode(self):
        with patch.dict("os.environ", {"CODEX_APP_SERVER_WS_URL": ""}):
            self.assertEqual(workspace.route_codex("test", PRIMARY, TREE), "not-configured")

    def test_rejects_network_urls(self):
        with self.assertRaises(RuntimeError):
            workspace.desktop_socket("ws://localhost:9000/rpc")

    def test_real_unix_socket_and_private_alias(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket(socket.AF_UNIX) as sock:
            root = Path(temp).resolve()
            target = root / "s"
            sock.bind(str(target))
            alias = root / "entry"
            alias.mkdir(mode=0o700)
            (alias / "socket").symlink_to(target)
            url = f"ws+unix://localhost{alias}/socket:/rpc"
            self.assertEqual(workspace.desktop_socket(url), str(target))
            alias.chmod(0o755)
            with self.assertRaises(RuntimeError):
                workspace.desktop_socket(url)
