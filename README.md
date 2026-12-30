# AgentIsolation

## TL;DR

**Run Codex and Claude Code in parallel without mixing edits.** In a shared checkout, the last save to `app.ts` can overwrite your draft. AgentIsolation gives each session its own Git worktree and diff on first edit, then reuses them when you return.

- **APFS saves space on macOS.** Unchanged files share disk blocks. Each session can edit its own copy.
- **Setup is faster than a full copy in the example below.** Plain Git starts sooner by skipping `node_modules` and build outputs.
- **Fewer disk reads aren’t guaranteed.** AgentIsolation reads tracked files to verify them.

## Before and after

One run per method on the same project and Mac mini, excluding Desktop and model startup.

| New worktree | Ready in | Dependencies and build outputs |
| --- | ---: | --- |
| Plain Git | 1.28 s | Missing |
| Git plus a full copy of dependencies and outputs | 35.29 s | Independent copies |
| **AgentIsolation** | **8.08 s** | Independent files sharing unchanged blocks |

In a separate Codex Desktop test, **three parallel sessions** took **71.4 s** to prepare. Each saw **849 MiB** of files. Together they used an estimated **95.7 MiB** of extra disk space, including metadata. [Test details](skills/workspace-isolation/APFS.md#single-worktree-comparison)

## Setup

Copy [`skills/workspace-isolation`](skills/workspace-isolation) to `.agents/skills/workspace-isolation/` in your project.

| Client | Setup | Verified on macOS |
| --- | --- | --- |
| Claude Code CLI | Add `@.agents/skills/workspace-isolation/SKILL.md` on its own line in `CLAUDE.md`. | Parallel edits and session recovery |
| Claude Code in Desktop | Same [Claude setup](skills/workspace-isolation/desktop.md#claude-code). Use local Code mode with **Worktree** off. | Working directory and **Changes** panel switch together |
| Codex CLI and Desktop | In `AGENTS.md`, tell Codex to follow `.agents/skills/workspace-isolation/SKILL.md` before editing. | Separate edits per thread. Desktop review follows with [optional setup](skills/workspace-isolation/desktop.md#codex-desktop). |

**Python** gets a [private `.venv` with `uv`](skills/workspace-isolation/APFS.md#different-package-versions), using cached wheels by default. On APFS, **Rust and Go** can [reuse ignored `target/` and `vendor/`](skills/workspace-isolation/APFS.md#rust-and-go) with independent writes in each worktree.

## How it compares

| Tool | Preparing a worktree |
| --- | --- |
| [Codex](https://learn.chatgpt.com/docs/environments/git-worktrees) | Select files with `.worktreeinclude` or run a [setup script](https://learn.chatgpt.com/docs/environments/local-environment). |
| [Claude Code](https://code.claude.com/docs/en/worktrees) | Copy selected files or [link shared directories](https://code.claude.com/docs/en/large-codebases). |
| [Worktrunk](https://worktrunk.dev/step/) | Run `wt step copy-ignored` directly or via a hook. Supported filesystems can share blocks. |
| **AgentIsolation** | On first edit, automatically clone eligible files and ignored folders using APFS. |

## Limits

- Up to four linked worktrees per repository, each starting from the last commit.
- Cloning ignored directories requires macOS and APFS. Rebuild before running cached binaries.
- Worktrees don’t restrict access to other directories.

Copyright © 2026 Burak Karahan · [GNU GPL v3.0 only](LICENSE)
