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

Two worktrees can run different versions of the same package. Install dependencies from the project directory inside each worktree. For Python, create a local environment with `python3 -m venv .venv` in each worktree and use its `.venv/bin/python` to install and run packages.

In a local test, the APFS helper cloned two copies of an ignored `node_modules` directory containing `semver` 6.3.1. It skipped the ignored `.venv`. An offline npm upgrade changed only the second copy to 7.8.5. The source and first copy kept 6.3.1. Separate Python environments used `idna` 3.19 and 3.22. All four processes ran concurrently, loaded packages from their own worktrees and passed version comparison or domain name conversion checks. Both worktrees used the same Node and Python runtimes.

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
