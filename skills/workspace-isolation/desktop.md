# Desktop routing for AgentIsolation

## Claude Code

Use a local Code session opened on the main project folder. Leave the app's own Worktree toggle off so the session starts in that folder. Import the instructions with `@.agents/skills/workspace-isolation/SKILL.md` in the project's `CLAUDE.md`. Keep the helper in the committed project if you want it available inside each worktree. Claude needs no extra background service or Dock configuration.

On the first edit, `claude prepare` verifies the session's detached checkout under `.claude/worktrees/.session-worktrees/`. The assistant passes only the verified absolute path to [EnterWorktree](https://code.claude.com/docs/en/worktrees). This moves the session and its Changes panel together. The shared registry at the project root keeps the four-worktree limit across both clients. A read-only lookup requests no switch.

To check routing, leave a draft in the primary checkout, open Changes and ask for a different one-line edit. The panel should show only the session edit. Ask for `pwd -P` and `git rev-parse --show-toplevel` again. Both should report the assigned directory.

- A shell `cd` alone can leave Changes on the primary checkout. If a session used `cd` before entering, return to the original project root and run `prepare` for the same session before calling `EnterWorktree`.
- Existing sessions retain their assigned paths. Claude may request approval when entering an existing worktree outside `.claude/worktrees/`. Verify the path before accepting.
- In restricted CLI runs, file permissions relative to the initial directory can stop matching after the switch. Scope permission to the exact target file. If the client omits the tool entirely, only explicit file paths are available.

## Codex Desktop

### One-time setup for the Dock

Use the signed-in macOS account that owns the Dock. This setup expects Git, Python 3, `uv`, and the bundled Codex CLI inside `/Applications/ChatGPT.app`. Run these commands from the skill directory. The first command can download the pinned dependency.

```sh
uv run --no-project --no-config --no-env-file --with-requirements requirements.txt python3 -I -B -c 'import websockets.sync.client'
python3 -I -B scripts/dock.py install
```

Save active work before quitting the main application. Open it from the usual Dock icon after installation. Clicking an already running app just brings the existing process forward. No Terminal window or Python process needs to stay open.

Two LaunchAgents under `~/Library/LaunchAgents/` run in this user's graphical session.

- `local.workspace-isolation.app-server` keeps the app's bundled Rust server running on `~/.local/share/workspace-isolation/desktop.sock` while the user is signed in. It uses the normal Codex profile. The listener is local to the machine. The socket directory must be private.
- `local.workspace-isolation.desktop` waits for the socket at login, exports `CODEX_APP_SERVER_WS_URL` through `launchctl`, then exits. The address also reaches commands started by the server. The GUI environment variable is user-wide, so other newly launched clients that honor it can use the same server.

The jobs work independently of this repository. Automatic workspace changes apply only to projects using this version of the helper. Run the setup on the same Mac as the project and app-server. The helper checks for a single local environment. A remote device selected in another Desktop window needs its own verification.

### What happens on the first edit

1. The project's instructions invoke `codex prepare`. The helper derives the assignment from `CODEX_THREAD_ID`, verifies its detached checkout, and checks the loaded thread's identity, working directory, and local environment.
2. If necessary it sends only `threadId` and `cwd` to `thread/settings/update`. It waits until both the thread and the environment point to the verified worktree. The current turn uses an explicit path. Subsequent turns inherit the new directory.
3. The helper registers the same root with `thread/attachment/add` as an unmanaged local worktree, using its absolute path as the identity. This lets an open Review panel follow the tree. Repeating the operation also repairs a missing attachment after an interrupted update. The helper preserves existing attachments and user selections. A manually pinned review target can still override the default.
4. `locate` only resolves a workspace. It never creates a checkout or contacts Desktop.

### Verify

In a fresh chat open the unstaged changes view and leave the worktree selector untouched. Confirm the primary checkout has a distinctive draft. Ask for a one-line edit to `value.txt`. Only the worktree diff should remain. In a follow-up turn run `pwd -P` without a working directory override. Check that the path matches the worktree and verify the panel or its Git reads separately. A successful server response alone cannot confirm the visible diff.

Run local tests with `uv run --no-project --no-config --no-env-file --with-requirements requirements.txt python3 -I -B -m unittest discover -v -s scripts`. The tests use temporary files, a local socket and simulated launch jobs.

### Troubleshooting and removal

- Check `launchctl getenv CODEX_APP_SERVER_WS_URL` and `test -S "$HOME/.local/share/workspace-isolation/desktop.sock"`. If the CLI path changes after an app update, check the installation before restarting Desktop. The installer refuses conflicting jobs and a different published URL.
- With no endpoint, `prepare` reports `not-configured`. Use the explicit workspace path. If a configured endpoint fails validation, stop editing and retry the same command once it is available. Use the host's normal approval process for Git registration and local socket access.
- To undo this setup, finish any work using the shared server, quit those clients and run `python3 -I -B scripts/dock.py uninstall`. Reopen Desktop normally. This unloads the two jobs and removes their matching configuration. Worktrees and saved chats remain in place.
