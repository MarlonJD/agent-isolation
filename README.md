# AgentIsolation

AgentIsolation gives each **Codex** thread or **Claude Code** session its own Git worktree on the first edit. Parallel sessions can change the same file without overwriting each other’s work or your local drafts. On macOS, APFS shares unchanged data, including eligible `node_modules` and `build` folders.

## Setup and compatibility

Copy [`skills/workspace-isolation`](skills/workspace-isolation) to `.agents/skills/workspace-isolation/` in your project.

| Client | Project setup | Verified on macOS |
| --- | --- | --- |
| Claude Code CLI | Add `@.agents/skills/workspace-isolation/SKILL.md` on its own line in `CLAUDE.md`. | Parallel sessions kept separate edits. Resuming a session recovered its file. |
| Claude Code in Desktop | Use the same `CLAUDE.md`. Open the project in local Code mode with **Worktree** off. | `EnterWorktree` switched the working directory and the open **Changes** panel together. |
| Codex CLI and Desktop | In `AGENTS.md`, tell Codex to follow `.agents/skills/workspace-isolation/SKILL.md` before editing. | Each thread kept its edits. Desktop review followed the worktree with the [optional setup](skills/workspace-isolation/desktop.md#codex-desktop). |

Claude Desktop needs no extra service. [Claude Code setup and permissions](skills/workspace-isolation/desktop.md#claude-code)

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
| Open three worktrees | 849 MiB visible per session, with an estimated **95.7 MiB of extra disk space combined**. |
| Edit all three files | **16 KiB** of private file data per session. The originals stayed unchanged. |
| Resume each session | All three kept their own edits. Git showed only the project README. |

## Trade-offs

- Starting all three sessions in parallel took **71.4 seconds**. [Test details and disk estimates](skills/workspace-isolation/APFS.md)
- The limit is four linked worktrees per repository. Automatic dependency cloning requires macOS and APFS.
- Worktrees start from the last commit. Local drafts stay in the original checkout. Cached builds can be stale.
- Git worktrees alone do not restrict access to other directories.

Copyright © 2026 Burak Karahan · [GNU GPL v3.0 only](LICENSE)
