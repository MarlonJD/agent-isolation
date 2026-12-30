# AgentIsolation on APFS

New macOS worktrees share the unchanged file data of the primary checkout. Each worktree has independent file identities, a detached HEAD and its own Git index. No extra service, package or setting is required for cloning. A resumed session keeps its existing files. Other platforms use normal Git checkout.

## How it works

1. Pin the primary checkout's committed HEAD and build its file list in a private temporary index. Ignore untracked files and the primary index.
2. For regular files with matching Git content, appropriate permissions and no conflicting local metadata, use Darwin [fclonefileat](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/clonefile.2) on the verified open file descriptor. Prepare the parent directories once. Two workers process groups of 128 paths for larger trees. Never follow a substituted symlink. Git materializes other entries from the pinned tree, including locally changed or missing files, symlinks and paths with checkout transformations.
3. Validate the result with Git before registering a [detached worktree without checkout](https://git-scm.com/docs/git-worktree). Move the prepared files and index into place on the same volume. A clone error aborts preparation before registration. Each live preparation reserves one of four slots with a directory lock. Distinct sessions can prepare concurrently. Another request for the same session waits for the first one to finish. Git registration and ownership checks remain serialized.
4. The `storage` field reports the creation method and, on macOS, `cloned` and `fromGit` path counts. Counts describe preparation. Use filesystem measurements for current disk usage. There is no retroactive conversion or global Git override.
5. The helper reports `timingMs` for the current invocation. `total` measures resolution through routing inside the helper. The phase fields identify initial lock wait, file preparation, publication wait, Git registration and Desktop routing when applicable. Other checks and overhead are included in the total.

A full rewrite of one file can allocate its entire size. Build outputs, dependencies generated in each worktree and files Git has to materialize separately can also consume space. Worktrees share the Git object database. Git staging can add objects to that database. File and index isolation does not restrict process access to other paths.

## Automatic dependency and build cloning

On macOS, preparation discovers fully ignored directories using the primary checkout's Git rules. It includes `node_modules` and `build` and, next to a checked-out `package.json`, `dist`, `.nuxt` and `.output`. The directory's parent must already exist in the committed checkout. Tracked entries take precedence. Untracked project roots, the session pool and symlinked directory roots are excluded.

Four workers clone independent packages and build directories with Darwin clonefileat. They recreate relative links and verify the targets inside the staged checkout after all packages have arrived. The helper stops before registration on unsafe links, unsupported file types, recognized credential names, unexpected untracked files or a failed clone. It never runs installation or build scripts. A new assignment records paths and counts in `storage.artifacts` and elapsed milliseconds in `timingMs.artifacts`. Resuming a session preserves its own files without copying again.

Only use trusted local projects. Ignored content can include stale code, embedded credentials or paths pointing to the primary checkout. Filename checks cannot detect arbitrary secrets. Keep the source dependencies and build outputs stable during creation. These are per-file snapshots without a guarantee of cross-file consistency. A lockfile change can require reinstalling dependencies or rebuilding. The helper does not rewrite application-specific caches, limit process access or manage external pnpm stores.

### Rust and Go

New worktrees also clone these existing, fully ignored directories, including in nested projects. The sibling manifest must be a regular file in the committed checkout.

| Directory | Required sibling | How to use it |
| --- | --- | --- |
| Rust `target/` | `Cargo.toml` | Run `cargo build` before using the [cached output](https://doc.rust-lang.org/cargo/reference/build-cache.html). |
| Go `vendor/` | `go.mod` or `go.work` | Use `go build -mod=vendor` with the matching [module](https://go.dev/ref/mod#vendoring) or [workspace](https://go.dev/ref/mod#go-work-vendor). |

APFS preserves timestamps. A cached Rust binary can still contain the primary checkout's path. For Cargo projects the helper gives cloned, tracked `.rs` files fresh timestamps in the new worktree so Cargo rechecks local code. Custom build scripts may need a clean build. Keep Cargo output paths and Go workspace selection local to each worktree. The helper leaves toolchain settings and global caches alone.

Tracked vendor trees come from Git. The helper never generates missing Cargo outputs or Go dependencies and preserves existing worktrees. Regenerate vendored dependencies in the worktree if the module or workspace changes.

#### Parallel build measurements

On an Apple silicon Mac mini, three trials each started with a fresh sample repository, two detached worktrees and four parallel offline builds. The Rust binary used `regex` 1.11.1 and printed its compile-time project path. The Go program used `golang.org/x/text` v0.45.0. Each source checkout had a 75.08 MiB `target/` and 1.44 MiB `vendor/`. Tools were Cargo and rustc 1.101.0 and Go 1.27.1.

| Both worktrees together | AgentIsolation | Plain Git |
| --- | ---: | ---: |
| Preparation including Git registration | 0.341 s | 0.038 s |
| Additional disk space after preparation | 0.30 MiB | 0.16 MiB |
| Preparation plus first parallel builds | 1.05 s | 3.14 s |
| Additional disk space including first builds | 20.05 MiB | 147.32 MiB |

Each row reports the median of three trials. The helper prepared the two sessions concurrently. The control ran two sequential `git worktree add --detach` commands, then regenerated `vendor/` before each Go build and compiled Rust dependencies from scratch. Both methods used the same populated external caches. Timings exclude measurements, application launches, Desktop and model startup.

Disk figures use the change in allocated space on a separate APFS volume, including Git records and filesystem metadata. They exclude the seed checkout and external caches. In every new AgentIsolation worktree, all 232 nonempty files in the two directories had separate inodes, matching source clone IDs and zero initial private data bytes. Two ordinary byte copies of the directories alone took 154.32 MiB.

Cargo reused five dependencies and rebuilt the application with its own worktree path. After separate edits to Rust sources and the same vendored Go file, parallel rebuilds took 0.36 s. Both programs produced session-specific results after resuming. The primary files, index and refs stayed unchanged.

To repeat the offline isolation check on macOS with Go and Cargo installed, run `python3 -I -B -m unittest discover -s scripts -p test_rust_go.py` from this directory. The test uses a local Go module and a dependency-free Rust binary. It does not perform the volume benchmark.

## Local verification

From the directory containing this file, run the following command on macOS with a trusted local Git checkout that has at least one cloneable file of 8 KiB or more.

```sh
python3 -I -B scripts/verify_apfs.py /path/to/local/repository
```

The verifier reads the committed snapshot through local Git, disables lazy fetch and LFS downloads, then creates a new private test repository under the temporary directory. It retains the fixture at the printed path, including the control checkout and three test worktrees. Allow space for the initial snapshot and the standard Git control. It does not register worktrees in the supplied repository, call a model, or modify a Desktop thread.

The verifier requests [APFS private size and clone ID](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/man/man2/getattrlist.2) from the filesystem. Private bytes are blocks that deleting the file would free immediately. The figures cover regular file contents, symlinks, per-worktree Git files and the session record. They exclude shared Git objects, parent directories, APFS metadata and other volume-wide changes. Apparent file size and `du` cannot establish block sharing.

### Mac mini storage results

A local snapshot of Homebrew `83c9802fb54c60a612d52b264808c099b39a0687` had 3,384 tracked paths, including 3,218 regular files with 18,596,310 logical bytes and 166 symlinks. All 3,214 non-empty regular files shared the source clone IDs initially in all three AgentIsolation worktrees. None shared inodes with the source. Git recreated the symlinks, with zero private data bytes reported.

| Per worktree | Private file data | Git and session files | Measured total |
| --- | ---: | ---: | ---: |
| Standard Git on creation | 26.05 MiB | 440 KiB | 26.48 MiB |
| AgentIsolation on creation | 0 B | 440 KiB | 440 KiB |
| AgentIsolation after an in-place 4 KiB edit | 16 KiB | 440 KiB | 456 KiB |

The measured reduction on creation was 98.38% in this fixture. In the original serial implementation, one standard checkout took 0.414 s and three AgentIsolation requests finished in 3.582 s without Desktop routing. The helper reads and verifies files on creation, so disk savings can cost preparation time.

All three writers overwrote the same 4 KiB range in a 552,473-byte file with distinct data. Byte comparisons, isolated diffs, separate indexes, stable session reuse and unchanged source and control checkouts passed. Saving the complete file via rename then cost 540 KiB of private data in one worktree. The other two stayed at 16 KiB each. Staging the replacement affected only the selected worktree's index.

### Parallel creation and live Desktop verification

Two batches each started three persistent threads on the signed-in Mac mini Desktop app-server. Each batch used a separate local snapshot of the same 3,384 paths. The initial commands came from the threads' own shells with the host's session identity and local socket. The timer started with the first thread creation request. After all three were loaded, the clients launched the helper together. Timing stopped once the last independent client had confirmed the new thread directory, its local environment directory and its single worktree attachment. The local test clients had already connected before timing began.

| Wall time | Serial preparation | Parallel preparation |
| --- | ---: | ---: |
| First thread verified | 5.800 s | 5.497 s |
| All three verified, from helper commands | 11.725 s | 5.385 s |
| All three verified, including thread creation | 12.214 s | 5.778 s |

This run reduced the wall time for three ready threads by 52.7%. It is one matched comparison. Project contents, disk cache, machine load and startup overhead can affect results.

| Parallel thread | Prepare files and index | Git registration and file placement | Desktop connection and routing | Thread start through verification |
| --- | ---: | ---: | ---: | ---: |
| Amber | 3.498 s | 0.258 s | 0.216 s | 5.778 s |
| Cobalt | 3.254 s | 0.036 s | 0.244 s | 5.497 s |
| Jade | 3.330 s | 0.052 s | 0.652 s | 5.757 s |

The last column also includes thread and shell startup, interpreter launch, lock waits, repository checks and external verification. Per-thread durations overlap. A repeat invocation in the same loaded threads took 0.97–1.10 s and reused the three paths.

All three worktrees had separate indexes and initially shared the 3,214 non-empty file data streams. APFS reported 0 B of private file data and 472 KiB of administration files in each. Three writes to the start of the same README path produced three different first lines, each using 8 KiB of private file data. Only the expected file differed in each tree. The source contents and index stayed unchanged.

After unloading, all three threads resumed without a directory override. A separate model turn in each thread ran the same read-only command, with each model returning its own directory and first line. These turns took 7.25–8.43 s and fall outside readiness timing. The test checked the Desktop server and saved thread records. It did not time the visible review panel or verify its selection on screen. Ephemeral threads rejected worktree attachment registration and were excluded.

A separate contention test synchronized four in-flight preparations. A fifth owner was refused and two requests for the same owner resumed a single worktree.

### File preparation comparison

On the same Homebrew snapshot, three processes prepared files and private indexes at once. Each pair of runs used both implementations, alternating the order. The baseline used absolute paths. The updated helper pins both directory descriptors, uses relative paths with Darwin's no-follow protection on every component, and avoids redundant end-of-file reads and speculative Git index scans. The final Git content check still runs.

| Median preparation per group of three | Before | After |
| --- | ---: | ---: |
| Pair 1 | 2.905 s | 1.713 s |
| Pair 2 | 2.610 s | 1.694 s |
| Pair 3 | 2.585 s | 2.225 s |
| Pair 4 | 1.759 s | 1.620 s |
| Median of group medians | 2.598 s | 1.704 s |

The median fell 34.4%. These timings exclude Git registration, client startup and Desktop routing. The earlier 3.330 s median included concurrent activity from live threads, so it is a historical reference. In a separate local run with Git registration, three worktrees finished in 1.925 s. Each shared all 3,214 non-empty regular files and used 440 KiB of administrative files. Independent 4 KiB writes allocated 16 KiB per tree. Replacing a complete file used 540 KiB in the selected worktree.

### Dependency and build experiment before integration

In this earlier experiment, a separate step cloned an explicit list of ignored directories into fresh detached worktrees in private test repositories. It used APFS clonefileat for regular files and recreated relative symlinks. It checked distinct inodes, clone IDs, link targets, private sizes, tracked diffs and source state. No worktrees were registered in the original projects.

A pnpm monorepo had 3,335 tracked files and seven node_modules directories. Before a web build, those directories and the existing .nuxt data brought the logical file size to 753.99 MiB. A local test build then compiled two packages and generated the Nuxt server and client bundles in a disposable checkout, using local placeholder settings. It used Node 24.18.0, outside the project's declared Node 22 range. Build time, fixture setup, Desktop startup, verification and disk sampling are excluded from the following measurements.

| New local worktree | Tracked files and Git | Dependencies | Outputs | Wall time |
| --- | ---: | ---: | ---: | ---: |
| Existing dependencies and .nuxt | 2.792 s | 13.174 s | 0.025 s | 15.991 s |
| After build, serial dependency cloning | 3.244 s | 14.149 s | 0.518 s | 17.911 s |
| After build, four package workers | 3.297 s | 8.153 s | 0.505 s | 11.955 s |
| After build, four package workers, repeat | 4.399 s | 8.145 s | 0.438 s | 12.983 s |
| Separate fixture with node_modules and a 109.45 MiB build directory | 0.157 s | 0.265 s | 0.049 s | 0.471 s |

The post-build test included caches inside node_modules, .nuxt, .output and two package dist directories. All 67,776 non-empty files shared source clone IDs. All 4,463 symlinks resolved within the checkout. A one-byte write in a dependency and a separate one in a build output each allocated 16 KiB in the target and left source bytes unchanged. The separate build fixture used a committed parent repository and two existing ignored directories. Its local ignore rules were absent from that commit, so Git listed some dependencies as untracked.

To estimate filesystem overhead, a separate, private APFS disk image held the same layout and file sizes. The measurement used the volume's CapacityInUse and checked the corresponding decrease in APFSContainerFree after each step. The image used size-matched stand-ins for Git administrative files and three configuration examples. These are isolated-volume estimates of the incremental physical cost. Metadata allocation varies with the filesystem and over time.

| Data included | Logical regular files | Incremental APFS use |
| --- | ---: | ---: |
| Tracked monorepo files and administrative overhead | 182.14 MiB | 1.65–1.66 MiB |
| Monorepo with original dependencies and .nuxt | 753.99 MiB | 25.88–25.94 MiB |
| Monorepo with post-build dependencies, caches and outputs | 847.72 MiB | 27.27–27.29 MiB |
| Separate repository with node_modules and build | 149.59 MiB | 0.51 MiB |

The post-build dependency tree cost about 24.8 MiB in filesystem records even though APFS reported zero private file data at creation. Build tools can rewrite many files later. A shared writable directory symlink would allow changes to reach the original checkout. Reusing project caches also requires checking embedded absolute paths, secrets and compatibility with the selected commit.

### TypeScript benchmark

We tested [AgentIsolation 426d192](https://github.com/MarlonJD/agent-isolation/commit/426d1920317f71627ccb8666787eefc2d8784170) on a Mac mini with an M2 Pro, 16 GiB RAM and macOS 27.3. The tools were Git 2.56.0, Python 3.14.6, Node 24.18.0 and npm 11.16.0.

Each trial created two detached worktrees from the same commit in a fresh local Git repository. The generated TypeScript project had 261 tracked files, including 256 small modules and one entry point. Its ignored directories held 6,109 dependency files and 772 output files. The source checkout already had TypeScript 5.9.3, date-fns 4.4.0, Zod 4.6.7 and a successful incremental build. The npm download cache was warm. The benchmark ran offline.

| Method | How both worktrees were prepared |
| --- | --- |
| npm ci | Run `git worktree add --detach` and then `npm ci --offline --ignore-scripts --no-audit --no-fund` in each checkout. |
| Full copy | Add the Git worktrees and copy `node_modules` and `dist` with `cp -RP`. |
| Manual APFS clone | Add the Git worktrees and clone both directories with `cp -cRP`. |
| AgentIsolation | Call `workspace.assign` with two independent test keys. The helper finds the ignored directories and records each assignment. |

The four methods each ran once in every position across four rounds. Each phase ran concurrently for both worktrees. The timer stopped when both finished. For each trial we added setup time to the time for the first edit and build. Each column uses its own median. The checkout-only time in the README is the median of all 12 plain Git checkout phases. The first `git status` ran after setup, with optional locks disabled. Status checks, result verification, disk sampling, Desktop and model startup are outside the totals.

Manual APFS cloning took 2.10–2.89 s through the first build. AgentIsolation took 2.22–2.78 s. Their ranges overlap, so the small median difference does not establish a consistent speed advantage. In this comparison, only AgentIsolation selected the directories automatically and recorded which worktree to resume.

Each of the 256 modules exported a function that added its module number (0–255) to the input. `src/index.ts` imported all functions, reduced them to a sum and called Zod and date-fns. Each session edited a marker string in that entry point. Both worktrees ran `node node_modules/typescript/bin/tsc -p tsconfig.json`. TypeScript compiled `src/` to `dist/` with ES2022, CommonJS, strict checking, `skipLibCheck` and `esModuleInterop`. It emitted declarations and source maps and stored incremental state in `dist/cache.tsbuildinfo`. The npm install started with an empty output directory. The three reuse methods started with an existing build. The build time includes any benefit from the existing incremental cache.

Disk usage is the change in allocated bytes on a dedicated APFS disk image from before worktree creation through the end of each phase. It includes indexes, session records, directories and other filesystem metadata. The original checkout and external caches are excluded. Changes in container free space agreed within 4 KiB.

Both programs printed their own marker and the expected calculation in every trial. Git showed only the intended source edit. Edits to a dependency and the emitted JavaScript stayed private. The original source files, dependencies, outputs, index and refs stayed unchanged. Resuming both AgentIsolation sessions retained those edits and took a median of 0.15 s.

### Single worktree comparison

One local run per method on a Mac mini used the same committed snapshot and the same 12 ignored directories as the [Desktop test](#integrated-automatic-cloning-in-desktop). The timings cover worktree preparation and Git registration. They exclude fixture creation, Desktop routing, model calls and application builds. Host load and cache state can affect results.

| Method | Time | Private regular file data at creation |
| --- | ---: | ---: |
| `git worktree add --detach` with tracked files only | 1.28 s | 189.18 MiB |
| Same Git worktree plus independent copies of all 12 directories using `cp -RP` | 35.29 s | 1,030.72 MiB |
| AgentIsolation with all 12 directories | 8.08 s | 0 B |

The full-copy time adds 34.01 s of copying to the Git checkout. This comparison uses ordinary independent copies. Other tools can also use APFS clones. The last column measures private file blocks before edits and excludes links, Git records and filesystem metadata. The [three-session estimate below](#integrated-automatic-cloning-in-desktop) includes these costs.

AgentIsolation spent 6.07 s preparing dependencies and outputs. Reusing the same assignment took 0.07 s. In a separate instrumented run, content verification read 182.14 MiB across 3,335 tracked files. That counts bytes read by the verifier. Filesystem caching and additional Git reads make physical disk traffic a separate measurement.

### Different package versions

**Node.** A local test cloned an ignored `node_modules` containing `semver` 6.3.1 twice. Upgrading one copy to 7.8.5 left the other copy and the original at 6.3.1.

**Python.** On `prepare`, both clients check the worktree root for `pyproject.toml`, `uv.lock`, `requirements.txt`, `.python-version` or a `.py` file. Install `uv` and a compatible Python interpreter first. Running the helper with Python 3.11 or later allows it to read unlocked project metadata. The worktree can use a different interpreter.

- The helper creates a [relocatable environment](https://docs.astral.sh/uv/reference/cli/#uv-venv--relocatable) in a temporary folder within that worktree. It requests [copy-on-write installation](https://docs.astral.sh/uv/reference/settings/#link-mode) from the shared uv cache. Keep the cache on the same APFS volume for space savings.
- The first matching source wins. A project with `uv.lock` uses [locked sync](https://docs.astral.sh/uv/concepts/projects/sync/) for third-party dependencies. Otherwise uv installs from `requirements.txt` or static `[project].dependencies` in `pyproject.toml`. Script-only projects start with an empty environment.
- Setup defaults to offline mode, uses local wheels or the cache, and disables source builds and editable installs. It does not download Python. Set `UV_OFFLINE=0` for a trusted project to allow package downloads. The helper skips uv configuration files, so pass private index settings through the environment if needed.
- A successful install publishes `.venv` by rename. A failed install leaves the Git assignment available for a retry. `locate` never prepares an environment. Later calls to `prepare` preserve existing package versions. Use the returned `python.interpreter` or `.venv/bin/python` inside the worktree. To change a package in one session, run `uv pip install --python .venv/bin/python --link-mode clone 'package==version'` there.

#### Python measurements on a Mac mini

A small Git project pinned NumPy 2.5.3, Pillow 13.0.0 and Pygments 2.21.1 with Python 3.12.14 and uv 0.12.6. Five runs used local wheels without downloads. Each started with a fresh uv cache, prepared a second worktree using that cache and resumed the second session. Times are medians. The full command includes interpreter startup, Git operations and Python preparation. It excludes Desktop and model startup.

| Operation | Full command | Python step | Extra APFS space |
| --- | ---: | ---: | ---: |
| First worktree including a new uv cache | 403 ms | 202 ms | 40.18 MiB |
| Another worktree with the same dependencies | 285 ms | 78 ms | 0.78 MiB |
| Resume | 140 ms | 7 ms | No measurable increase |

Disk figures come from a separate APFS volume, including Git records and filesystem metadata. Two additional worktrees each used 0.78 MiB. Both volume usage and container free space agreed. A plain Git worktree with the same wheels installed using pip without bytecode compilation added 39.41 MiB. These figures exclude the original checkout, the interpreter and wheel archives.

The worktrees shared 1,388 nonempty package files by APFS clone ID, with distinct inodes. Updating only one environment to NumPy 2.5.5 added 22.53 MiB including the cached new version. Concurrent processes loaded their own packages after resume. A private edit to a Pygments file allocated 4 KiB and left the other copies unchanged.

### Integrated automatic cloning in Desktop

Three new persistent Desktop threads started together on a Mac mini. They shared a private scratch repository built from a committed pnpm monorepo and pre-existing local dependencies and outputs. The fixture also included a worker compiled into an ignored `build/` directory. Each thread's own shell ran the installed preparation command once with the host's session identity. No artifact list or target path was supplied. A second client verified the thread directory, local environment directory and a single worktree attachment. The app-server was already running. The timings exclude initial fixture creation, compilation, a model response and visual rendering of the review panel.

| Session | Tracked preparation | Automatic cloning | Git registration | Desktop routing | Elapsed from first launch until verified |
| --- | ---: | ---: | ---: | ---: | ---: |
| Cedar | 8.01 s | 56.06 s | 0.07 s | 2.51 s | 69.57 s |
| Linden | 8.15 s | 56.05 s | 0.41 s | 1.33 s | 71.43 s |
| Maple | 8.26 s | 55.62 s | 0.20 s | 1.66 s | 69.57 s |
| Rowan, separate single start | 18.01 s | 26.18 s | 0.06 s | 0.93 s | 48.86 s |

The three parallel durations overlap. Elapsed time also includes thread creation, shell and interpreter startup, lock waits, repository checks and the second client's readback. The single start was a separate run on a busy volume. Host load and cache state varied.

Each worktree contained seven dependency directories and five output directories, totaling 64,836 automatically cloned regular files and 4,463 relative symlinks alongside 3,335 tracked files. Every link resolved within its worktree. In each of the three parallel worktrees all 68,069 non-empty regular files shared source clone IDs but had distinct inodes. Measured private content and link bytes were zero at creation. Git and session files accounted for 424 KiB each before filesystem metadata.

A separate APFS volume measured the cost of the same three layouts with the installed preparation code and file sizes matching the per-worktree Git administration. The temporary volume used real private indexes and size-matched stand-ins for the remaining Git records. Both allocated space and the container free-space delta agreed. The source was already on the volume when measurement began. The isolated measurements include filesystem metadata and estimate incremental use on the host.

| Replica | Tracked files and administration | Dependencies and outputs | Total |
| --- | ---: | ---: | ---: |
| First | 1.72 MiB | 30.34 MiB | 32.06 MiB |
| Second | 1.68 MiB | 30.13 MiB | 31.81 MiB |
| Third | 1.71 MiB | 30.12 MiB | 31.83 MiB |

The three replicas used 95.70 MiB in aggregate, averaging 31.90 MiB for 849.00 MiB of logical regular files per worktree. The earlier experiment used a smaller layout and a separate copying routine.

Three threads appended independent markers to the same tracked README, TypeScript dependency README and worker build output. The new private file data per worktree was 4 KiB, 4 KiB and 8 KiB respectively. Git listed only the tracked README. All three assignments retained the markers on repeat preparation. The fourth checkout, source contents, original Git index and original project worktree list were unchanged.

A separate local scheduling comparison ran three independent helper processes with prebuilt tracked checkouts. Automatic dependency and output preparation took 18.72 s in parallel and 19.12 s when queued one at a time. This single pair provided no clear reason to serialize the operation. It excludes thread startup, Git registration and Desktop routing.
