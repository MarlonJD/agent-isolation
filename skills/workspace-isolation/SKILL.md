---
name: workspace-isolation
description: Isolate Git edits by Codex thread or Claude Code session, resume the same worktree and route the Desktop changes panel to it.
---

# AgentIsolation

Only Codex Desktop needs the one-time [Desktop setup](desktop.md) on macOS. Never start another server from a thread.

Run exactly one command at the project root before edits, selecting the current host. A Claude Code process launched by Codex must still choose Claude.

- Codex uses `uv run --no-project --no-config --no-env-file --with-requirements .agents/skills/workspace-isolation/requirements.txt python3 -I -B .agents/skills/workspace-isolation/scripts/workspace.py codex prepare`. For read-only lookup or when `CODEX_APP_SERVER_WS_URL` is absent, plain `python3 -I -B` also works.
- Claude Code uses `python3 -I -B .agents/skills/workspace-isolation/scripts/workspace.py claude prepare`

The script obtains the session ID from the host. Never supply, invent or overwrite an ID. Use `locate` instead of `prepare` for read-only tasks. A read-only response with no workspace permits inspection of the source only.

## Claude Code

When `prepare` returns `next.tool` equal to `EnterWorktree`, call that built-in tool immediately with exactly `next.input` (only `path`). Load the tool first if deferred. A shell `cd` into the worktree before this call prevents the switch. Never use `name`, create another tree, or call `ExitWorktree`. When `next` is absent, keep the current assignment.

Verify plain `pwd -P` and `git rev-parse --show-toplevel` both equal `workspace` before editing. Keep subsequent commands inside that worktree, including Git checks. Stop on a failed switch, path mismatch or denied approval. If a restricted CLI does not expose the tool at all, work only with explicit absolute paths and report that only file isolation is available.

## Both clients

On success use the absolute `workspace` in the JSON result as the project root for all operations, including tests and Git. Specify that working directory on each shell call. Use absolute paths in edits and patches. Check the resulting file in the assigned workspace. Do not open another chat.

Codex `prepare` changes the loaded thread's working directory and registers the verified tree for Desktop review. The `desktop` field reports `updated`, `already-selected`, or `not-configured`. The running turn can still start commands in the previous directory. The next turn inherits the new default. With `not-configured`, use the returned path explicitly and report that Desktop routing is unavailable. Never claim visual verification from the helper output alone.

`locate` only looks up an assignment. It never allocates a worktree or changes Desktop settings.

On macOS, new worktrees use [APFS copy-on-write](APFS.md) for eligible files automatically. This includes fully Git-ignored `node_modules` and `build` directories and package outputs (`dist`, `.nuxt`, `.output`) under committed parents. Check `storage.artifacts` for the paths and counts. Treat these local snapshots as caches. Verify dependency and build compatibility before relying on them. Reuse existing assignments as they are. Never retry a failed APFS clone with a full directory copy.

For [Rust and Go](APFS.md#rust-and-go), check that Cargo's output directories and the active Go workspace belong to this worktree. Build with Cargo before running a cloned binary. Use `-mod=vendor` when testing vendored Go dependencies. Never direct builds into another checkout.

When `prepare` returns `python`, use its absolute `interpreter` for Python commands and tests. Install packages only in that worktree, using `uv pip install --python <interpreter> --link-mode clone`. Do not use an inherited virtual environment. The [Python setup](APFS.md#different-package-versions) uses cached wheels offline by default and preserves local package changes on resume.

On failure or ambiguous ownership, stop without editing, preserve all work, and report the error. If the host requires permission to register a Git worktree or use its private socket, use its regular approval process to retry the same helper command. Never loosen permissions. The workspace starts at committed HEAD. If the task needs source-only changes, ask how to handle those. Report the workspace path on completion.
