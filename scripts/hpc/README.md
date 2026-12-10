# Running the Gate on a Slurm cluster

This runbook runs the Gate on a Lean development that ships a `comparator.json`, for example the Riemann
Hypothesis development. You need:

- a Linux cluster with Landlock ABI ≥ 4 (kernel 6.7 or later);
- Python 3.11 or later;
- git and curl on the login node;
- for the comparator baseline only, `bwrap` (bubblewrap) on the compute nodes.

Lean uses no GPU, so use a CPU partition.

## 0. Get the repository onto the cluster

On the login node:

```bash
git clone https://github.com/vaibhav-baj/QED_LEAF.git ~/QED_LEAF
```

Without network access from the login node, bundle a clone elsewhere and copy it over:

```bash
git bundle create qedleaf.bundle main                # on a machine with the repository
scp qedleaf.bundle <user>@<login-node>:~
git clone ~/qedleaf.bundle ~/QED_LEAF                # on the login node
```

## 1. Check a compute node (5 minutes)

```bash
sinfo -s                                    # pick a CPU partition
srun -p <cpu-partition> -N1 -c4 -t 00:05:00 bash -c '
  uname -r
  python3 -c "import ctypes; l=ctypes.CDLL(None, use_errno=True); print(\"Landlock ABI\", l.syscall(444, None, 0, 1))"
  lscpu | grep -E "Model name|^CPU\(s\)"; free -g | head -2
  echo "TMPDIR=${TMPDIR:-unset}"; df -h ${TMPDIR:-/tmp}
  command -v bwrap || echo "bwrap: not installed"'
```

The Landlock ABI must be 4 or higher; otherwise the Gate can only return `inconclusive` on that node.

## 2. Prepare on the login node (needs the network, builds nothing of the project)

```bash
cd ~/QED_LEAF
# optional, if $HOME is small: export ELAN_HOME=/scratch/$USER/elan  (keep it set for the jobs too)
scripts/hpc/prepare_login.sh /scratch/$USER/rh \
  https://github.com/leanprover-community/riemann-hypothesis \
  91b273530883b723ef4422436e0dc3557749325a rh
```

The script does the following:

1. installs elan if it is missing, the project's toolchain (4.37.0-rc1) and the policy package's toolchain;
2. clones the project at the commit;
3. fetches Mathlib's compiled files only, never the project's own, and builds any package that has no build tree;
4. builds `qedleaf-policy`;
5. writes the trusted spec, the candidate and the profile `lean-4.37.0-rc1-rh` under `/scratch/$USER/rh/gate`;
6. pins the profile against this cluster's binaries and checks the tool manifest.

It needs about 20 GB in the work directory and prints the `sbatch` lines to run next.

A project that is a folder of its repository takes the folder as a fifth argument. The two editions of
`lsernau/grh-lean` (Lean 4.35.0, Apache 2.0) are each their own Lake project:

```bash
export QEDLEAF_MEMORY_MB=393216 QEDLEAF_REPLAY_JOBS=128    # 384 GiB per process; Lean's replay in 128 processes
scripts/hpc/prepare_login.sh /scratch/$USER/grhc https://github.com/lsernau/grh-lean \
  72fead102f663d5c7a407964a13dc0cf9d977207 grhc grh-compact
scripts/hpc/prepare_login.sh /scratch/$USER/grh https://github.com/lsernau/grh-lean \
  72fead102f663d5c7a407964a13dc0cf9d977207 grh grh
```

Their `Challenge.lean` imports the project's `Statements.lean`, which defines what the theorems mean; the
preparation puts it in the protected specification with the challenge, and a candidate may not ship it.

## 3. Run the Gate (one whole node; Slurm's limit, default 48 h)

```bash
sbatch -p <cpu-partition> [-A <account>] [-t <hh:mm:ss>] \
  scripts/hpc/gate.sbatch /scratch/$USER/rh lean-4.37.0-rc1-rh ~/QED_LEAF
```

The build runs in node-local scratch: `$QEDLEAF_SCRATCH`, else `$TMPDIR`, else `/tmp`. Never point it at a
network filesystem (Lustre, NFS, GPFS). A RAM-backed `/tmp` is the best place when the node has the memory for
the build tree, the staged dependencies and the exports on top of the checkers' own use.

Four things keep a development of tens of thousands of modules within one node:

- **What every `lean` process opens is staged into node-local scratch.** At job start, the pinned packages
  (Mathlib's compiled files) and the Lean toolchain are copied there. The profile names the packages relative
  to `QEDLEAF_DEPS_DIR`, and the Gate verifies every pinned digest on the copies. On the first full run they
  were read over Lustre and NFS: 14 h at 173% CPU, 27% of it system time. `QEDLEAF_STAGE=0` skips the copy.
  A profile pinned before this change names the packages by absolute path; re-pin it, or the copies go unused.
- **Exports go to disk.** The exporter writes straight to the run directory, and the Gate reads each export
  in two streaming passes (`qed_leaf/gate/export_stream.py`). A 61.6 GB export needs about 1.5 h and 35–40 GB,
  never its own size in memory.
- **Lake's `.setup.json` files are deleted during the build.** Lake writes one per module listing its whole
  import closure: about 6 MB each, around a terabyte for 59,000 modules. The Gate deletes each one once its
  module is built (`QEDLEAF_REAP_SECONDS`, default 120). The evidence records how many files and bytes went.
- **Lean's thread pools are capped.** Lake and every `lean` it starts make one worker per hardware thread by
  default. With 768 of them the first fast build aborted after 5 minutes ("failed to create thread"); capped at
  256 the next one built all 59,233 modules in 30 minutes. The limit that was hit is not known (not `nproc`,
  pid_max, threads-max, max_map_count or overcommit; all measured). The job sets `QEDLEAF_LEAN_THREADS` (passed in
  as `LEAN_NUM_THREADS`) to 256, or to √(nproc / 2) under a smaller per-user process limit, which Slurm may hand
  down from the submitting shell. `node.txt` records the limits; set `QEDLEAF_LEAN_THREADS` yourself to override.
- **Lean's replay goes module by module** (profile `leanchecker` with `mode: per-module`, `jobs: N`;
  `scripts/from_comparator.py --replay-jobs N`). `leanchecker --fresh` replays the whole closure in one process:
  on the Riemann Hypothesis development (1,379,174 declarations) it reached the 1.1 TiB per-process cap after 8 h.
  Per module, Lean's kernel replays each module's own declarations against its imports (`qed_leaf/Replay.lean`,
  the code of `leanchecker`'s own per-module mode), the closure's modules dealt to N processes. The row is accepted
  only when every module of the closure was replayed; a kernel rejection anywhere rejects it. A module whose check
  the kernel abandoned ("excessive memory consumption", the process's `-M` limit; heartbeats; recursion depth) was
  not judged: the row is `oom`, `timeout` or `crash`, never `rejected`.
- **A memory governor paces the replay.** The shards' memory is uneven: on the RH development most of 128 finished
  within 90 minutes in a few GB, while five climbed past 150–300 GB each on modules whose kernel check is expensive,
  and the node ran out (job 16762). While `MemAvailable` is below a low watermark the Gate stops the running shard
  with the largest resident set (SIGSTOP), one per 5 s poll, keeping at least one running; above a high watermark,
  and only while no heavy shard runs (one paused before, or holding more than the low watermark), it resumes the
  smallest stopped one (SIGCONT): light shards first, then the heavy ones one at a time. The first policy, pause
  the smallest and resume the largest, locked job 16788: a stopped process keeps its memory, so parking the light
  shards freed nothing while the heavy ones grew until the node ran out; the operator applied the present policy
  by hand during that run. Nothing is killed and no judgement depends on it; pauses, their durations and the time
  under pressure go into the evidence (`invocation.replay.governor`) and `replay-governor.log`. Defaults: a tenth
  of the node's memory and twice that; `QEDLEAF_MEM_LOW_MB` / `QEDLEAF_MEM_HIGH_MB` override. Give the replay
  processes their own limit (section 3c) rather than most of the node: a module whose check runs away then fails
  fast instead of holding a terabyte for hours.
- **Required rows first, advisory rows after, `solo` rows last.** A kernel row that is not required is the kernel's
  first choice when the node runs out of memory (`oom_score_adj` 1000); beside the replay's peak on job 16762 that
  cost lean4lean, nanoda and con-ron their runs before they judged anything. The standalone backend now runs the
  required rows (the replay, con-leche) side by side first, then the advisory kernels side by side, then each
  `solo` row (a whole-closure replay such as `leanchecker-paranoid --fresh`) alone. `QEDLEAF_CHECKER_JOBS` (default
  4 in this job; 1 runs them one after another) bounds each phase. Each can take hours and around 150 GB on a
  development this size. Disagreements are judged only once all phases have finished; the evidence records
  `invocation.checker_phases`.
- **Step logs' `cpu=` is the step's own.** The runner reaps each child with `wait4` and keeps its rusage; before
  that it took the difference of `RUSAGE_CHILDREN`, which counted every sibling reaped meanwhile (job 16765:
  nanoda 161,345 CPU-s in 1,300 s wall, with 128 replay shards finishing beside it). The first version of the fix
  (commit b68295f, 2026-11-29) hooked only `wait()`; the runner polls, and `poll()` reaped the child first, so jobs
  up to and including 16788 still log the inflated figures (and a cumulative maximum RSS). Logs' `cpu=` of
  concurrent steps before the second fix are inflated; their wall times are right.

## 3b. Replay the heavy shards alone

The full run 16788 could not hold the six heavy replay shards beside each other: three were killed by the node's OOM
killer at 300-400 GB while the paused ones held a terabyte, and one needed more than 830 GB alone. Pausing does not
return memory, so the memory governor's policy (pause the small shards, let the big one run) locked the node; the
operator inverted it by hand during the run (`babysit-16788.sh` in the results: light shards first, then one heavy
shard at a time, smallest first), which is the policy the governor should have had. Such shards get a node each:

```bash
# the module lists of the shards that did not finish, saved from the full run's workspace before the job ended
ls $W/results/16788-shards/            # qedleaf-replay-055.json qedleaf-replay-068.json ...
QEDLEAF_REPLAY_SHARDS="$W/results/16788-shards/qedleaf-replay-055.json" \
  sbatch --partition=long scripts/hpc/gate.sbatch $W lean-4.37.0-rc1-rh ~/QED_LEAF
```

The job stages and builds the candidate as the Gate does (about 35 minutes), then replays each listed shard in its own
process with `QEDLEAF_REPLAY_MEMORY_MB` (default 1,250,000 MiB) as Lean's `-M`, one after another; the driver appends
every module it starts and finishes to a progress file (kept as `replay-<shard>.progress` in the results) with the
process's peak resident set, so a shard that ends badly still names its module. `results/<job>/summary.json` holds one row per shard: the state `replay_verdict` gives it on its
own (`accepted`, `oom`, `timeout`, `crash`, `rejected`), wall and CPU seconds, peak RSS, modules done and the last
progress line. Several jobs on several nodes run in parallel; one shard per job is the safest division. The exit
code is 0 only when every listed shard was replayed and accepted. This is a record to be read beside the full run's,
not a verdict: the Gate's decision procedure never merges runs.

**Two views of the imports.** The six shards each held one module of a few hundred lines that still needed hundreds
of gigabytes alone (jobs 17841-17846: 103 passed a terabyte on `SliceTensors.AscSeedOfLocSub`), although the compiler
had checked the same modules within the 30-minute build. The difference is what the kernel is allowed to unfold.
Lean compiles a `module` file with its imports at the *exported* level: a definition not marked `@[expose]` is opaque
outside its module. The replay driver, like `leanchecker`, loads the *private* level, every body visible, and the
kernel's unfolding then runs away on these proofs (`leanchecker --fresh` did the same at 1.1 TiB in job 14608). Both
views judge the same proof terms; the exported view is the check the module system defines and the compiler
performed. `QEDLEAF_REPLAY_LEVEL=exported` selects it:

```bash
QEDLEAF_REPLAY_LEVEL=exported QEDLEAF_REPLAY_SHARDS="$W/results/16788-shards/qedleaf-replay-103.json" \
  sbatch --partition=long scripts/hpc/gate.sbatch $W lean-4.37.0-rc1-rh ~/QED_LEAF
```

`summary.json` carries `import_level`, and each shard's report repeats it as `level` together with
`not_module_system`, the number of modules that have only the private view because they do not use the module
system (0 on the RH development, whose files all do). State the level when reporting such a run: a private-level
acceptance is the stronger result, an exported-level one is the compiler's.

## 3c. One run that decides: the replay's own limit and the fallback view

The six shards of 3b ended the same way alone with 1.2 TiB (jobs 17841–17846): one module each at exactly the limit
after 5–12 hours, the kernel raising "excessive memory consumption detected" on a single declaration. Against the
*exported* view of their imports, the one Lean's compiler checks a module-system file against (definitions not
marked `@[expose]` opaque), the same six shards were accepted in about ten minutes each, the process under 6 GiB
(job 17878, `QEDLEAF_REPLAY_LEVEL=exported`). Until then no single run could decide, because the Gate never merges
runs. Two settings on the `leanchecker` row make one run do both, and the evidence says which modules were judged
in which view:

- `memory_mb`: each replay process's own `lean -M`, well below the profile's per-process limit, so a module whose
  check runs away fails fast (the six reached 128 GiB within an hour or two) instead of holding the node for hours;
- `fallback_level: exported`: a module the kernel gave up on against the private view is replayed once more
  against the exported view, in a fresh process with the same limit. A process that reported nothing (the node
  killed it) is retried once, whole, before that.

Regenerate the profile with both (the project clone, the toolchain and Mathlib's files stay; only `gate/` is
rewritten), leaving out the two advisory kernels that cannot finish at this size (lean4lean ran 17 h without
finishing in job 16788; the solo `leanchecker-paranoid --fresh` ran out of memory at 1.1 TiB in 14608):

```bash
cd ~/QED_LEAF
mv /scratch/$USER/rh/gate /scratch/$USER/rh/gate-before-fallback
export QEDLEAF_MEMORY_MB=1048576 QEDLEAF_REPLAY_JOBS=128 QEDLEAF_REPLAY_MEMORY_MB=131072 \
       QEDLEAF_REPLAY_FALLBACK=exported QEDLEAF_DROP_CHECKERS=lean4lean,leanchecker-paranoid
scripts/hpc/prepare_login.sh /scratch/$USER/rh \
  https://github.com/leanprover-community/riemann-hypothesis \
  91b273530883b723ef4422436e0dc3557749325a rh
sbatch --partition=long scripts/hpc/gate.sbatch /scratch/$USER/rh lean-4.37.0-rc1-rh ~/QED_LEAF
```

Expect about 12 hours: 35 minutes of staging and build, about two hours of export, index and scans, the replay
with con-leche beside it (the heavy shards fail at 128 GiB within one to two hours, the fallback takes minutes),
then con-ron and nanoda (36 minutes and 4.5 hours in job 16788), the ledger audit and the verdict. In the results,
`evidence.json` has `invocation.replay.views` (modules judged per view), `invocation.replay.fallback.modules`,
`invocation.replay.retried` and the governor's record; the `leanchecker` cell's diagnostic names the fallback
modules. A `failed` from the ledger audit would be a finding about the proof, since that audit has not yet run on
this development with the corrected `partial` scan; an `inconclusive` names the row that did not finish.

## 4. Run the baseline (optional, for the head-to-head)

Run it on the same partition:

```bash
sbatch -p <cpu-partition> scripts/hpc/comparator.sbatch /scratch/$USER/rh
```

## 5. Results

Results go to `/scratch/$USER/rh/results/<job-id>/`:

| file | contents |
|---|---|
| `summary.json` | the verdict (`passed` / `failed` / `inconclusive`) and its reasons |
| `runs/…` | the evidence, the certificate and the Gate's per-step logs with wall and CPU seconds |
| `node.txt` | node, kernel, Landlock ABI, QED_LEAF and project commits, exit status |
| `time.txt` | `/usr/bin/time -v` totals: wall time, peak memory |

The job's exit status is the Gate's: 0 `passed`, 1 `failed`, 2 `inconclusive`, 3 refused to start (no
Landlock). The comparator job writes `results/comparator-<job-id>/`: exit 0 okay, 1 rejected, 2 setup error.

Do not post these results to the project's own repository; its README asks not to. Report problems to
its maintainers privately.
