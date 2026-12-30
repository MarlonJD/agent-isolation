# AgentIsolation

## TL;DR

**Run Codex and Claude Code in parallel without mixing edits.** In a shared checkout, the last save to `app.ts` can overwrite your draft. AgentIsolation gives each session its own Git worktree and diff on first edit, then reuses them when you return.

- **APFS saves space on macOS.** Unchanged files share disk blocks. Each session can edit its own copy.
- **Reuse existing dependencies and build outputs.** New worktrees can start with their own `node_modules` and `dist` directories.
- **Verification still reads tracked files.** Disk space savings do not guarantee fewer reads.

## Benchmark

We made different edits to the same TypeScript file in two worktrees, then built both in parallel. Figures cover **both worktrees together** and show the median of four runs on an M2 Pro Mac mini.

| Method | Setup | Setup + first build | Extra disk after build |
| --- | ---: | ---: | ---: |
| Git + offline `npm ci` | 2.98 s | 3.94 s | 129.92 MiB |
| Git + full copy | 2.95 s | 3.95 s | 129.79 MiB |
| Git + manual APFS clone | 1.85 s | 2.76 s | 7.55 MiB |
| **AgentIsolation** | **1.81 s** | **2.65 s** | **5.53 MiB** |

- **Reusing packages and build outputs** cut total time by 32.9% and extra disk space by 95.7% versus installing from a warm npm cache.
- **For source-only edits, plain Git was faster.** It opened both worktrees in 0.08 s without dependencies.
- **Manual APFS cloning took about as long.** AgentIsolation also selected the directories automatically and resumed both sessions in 0.15 s with their edits intact.

[Method](skills/workspace-isolation/APFS.md#typescript-benchmark) · [Raw data](benchmarks/node-macos.csv) · [Large Node project](skills/workspace-isolation/APFS.md#single-worktree-comparison) · [Rust and Go](skills/workspace-isolation/APFS.md#parallel-build-measurements)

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
