# AgentIsolation

AgentIsolation gives each Codex thread or Claude Code session a Git worktree it can return to. On macOS, APFS shares unchanged data while keeping edits separate, even inside `node_modules` and `build`.

## How it compares

| Tool | Preparing a worktree |
| --- | --- |
| [Codex](https://learn.chatgpt.com/docs/environments/git-worktrees) | Select ignored files with `.worktreeinclude` or run a [setup script](https://learn.chatgpt.com/docs/environments/local-environment). |
| [Claude Code](https://code.claude.com/docs/en/worktrees) | Copy selected files or [link directories](https://code.claude.com/docs/en/large-codebases) to a shared copy. |
| [Worktrunk](https://worktrunk.dev/step/) | Run `wt step copy-ignored` directly or through a hook to share disk blocks on supported filesystems. |
| **AgentIsolation** | On first edit, automatically clone eligible tracked files and recognized ignored folders on APFS. Each session can write independently. |

## Example · three agents on one project

Three Codex sessions on a Mac mini edited the same project README, dependency README and compiled JavaScript file.

| Action | Measured benefit |
| --- | --- |
| Open three worktrees | 849 MiB visible per session, about **95.7 MiB extra disk space combined**. |
| Edit all three files | **16 KiB** of private file data per session. The originals stayed unchanged. |
| Resume each session | All three kept their own edits. Git showed only the project README. |

## Trade-offs

- Starting all three sessions in parallel took **71.4 seconds**. [Test details and disk estimates](skills/workspace-isolation/APFS.md)
- The limit is four linked worktrees per repository. Automatic dependency cloning requires macOS and APFS.
- Cached builds can be stale. Worktrees do not restrict access to other directories.

## Setup

Copy [`skills/workspace-isolation`](skills/workspace-isolation) into `.agents/skills/` in your project. In `AGENTS.md` or `CLAUDE.md`, instruct the agent to follow `.agents/skills/workspace-isolation/SKILL.md` before editing. [Desktop routing](skills/workspace-isolation/desktop.md) is optional.

Copyright © 2026 Burak Karahan · [GNU GPL v3.0 only](LICENSE)
