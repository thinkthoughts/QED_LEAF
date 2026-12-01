#!/usr/bin/env bash
#SBATCH --job-name=qedleaf-gate
#SBATCH --nodes=1
#SBATCH --exclusive
#SBATCH --mem=0
#SBATCH --time=48:00:00
#SBATCH --output=qedleaf-gate-%j.out
#
# The QED_LEAF Gate on one whole node, on what scripts/hpc/prepare_login.sh left in <work-dir>.
# Usage: sbatch [--partition=…] [--account=…] scripts/hpc/gate.sbatch <work-dir> <profile-id> <qed_leaf-checkout> [<candidate>]
#   <candidate> defaults to <work-dir>/gate/candidate; a rehearsal passes another (scripts/hpc/rh_smoke_candidate.sh).
#
# With QEDLEAF_REPLAY_SHARDS="<file> ..." (the Gate's qedleaf-replay-NNN.json module lists) the job builds the candidate as
# the Gate does and then replays those lists one process at a time, each with QEDLEAF_REPLAY_MEMORY_MB (default
# 1250000 MiB) as Lean's -M, instead of running the Gate: the heavy shards of a development whose full run cannot hold
# them beside each other (job 16788). QEDLEAF_REPLAY_LEVEL=exported replays each module against the view of its imports
# the compiler had (definitions not marked @[expose] opaque) instead of the private view (every body visible,
# leanchecker's), which on six RH modules exceeded a terabyte. Results: replay-shards.json and the step logs under
# results/<job-id>/.
#
# The Gate's workspace (the build of every candidate file) lives in node-local scratch ($QEDLEAF_SCRATCH, else
# $TMPDIR, else /tmp). Results go to <work-dir>/results/<job-id>/: the summary, the evidence and certificate,
# the Gate's logs, the node record and /usr/bin/time's totals. The workspace and the exports stay behind unless
# QEDLEAF_KEEP_EXPORTS=1 (the exports can be tens of GB).
set -uo pipefail
WORK="$(realpath "${1:?work dir}")"
ID="${2:?profile id}"
QEDLEAF="$(realpath "${3:?QED_LEAF checkout}")"
CANDIDATE="$(realpath "${4:-$WORK/gate/candidate}")"
PY="${PYTHON:-python3}"
export ELAN_HOME="${ELAN_HOME:-$HOME/.elan}"
export PATH="$ELAN_HOME/bin:$PATH" PYTHONPATH="$QEDLEAF" PYTHONIOENCODING=utf-8
export QEDLEAF_TOOLS_DIR="$WORK/tools/bin"
# independent checkers side by side (each can take hours and ~150 GB on a development of this size; 1 = one by one)
export QEDLEAF_CHECKER_JOBS="${QEDLEAF_CHECKER_JOBS:-4}"
# Threads. Lake and each `lean` it starts size their worker pools by the node's hardware threads (768 here), and the
# first fast build aborted 5 minutes in (job 14598: Lake, "failed to create thread"). Capping the pools at 256
# (QEDLEAF_LEAN_THREADS, passed in as LEAN_NUM_THREADS) let the next build finish all 59,233 modules in 30 minutes
# (job 14608). Which limit was hit is not known: not `nproc` (6.2 million there), pid_max, threads-max, the job's pids
# controller, max_map_count or strict overcommit, all measured. Slurm can hand a job a much smaller `nproc` (the
# submitting shell's soft limit, often 4096, counts threads), so the job also raises the soft limit to the hard one
# and, under a finite limit, caps the pools at sqrt(limit / 2): N `lean` of at most N workers stay within half of it.
NPROC_BEFORE="$(ulimit -Su)"
ulimit -Su "$(ulimit -Hu)" 2>/dev/null || true
NPROC="$(ulimit -Su)"
if [ -z "${QEDLEAF_LEAN_THREADS:-}" ]; then
  if [ "$NPROC" = unlimited ]; then
    QEDLEAF_LEAN_THREADS=256
  else
    QEDLEAF_LEAN_THREADS="$(awk -v l="$NPROC" 'BEGIN { n = int(sqrt(l / 2)); if (n < 8) n = 8; if (n > 256) n = 256; print n }')"
  fi
fi
export QEDLEAF_LEAN_THREADS
export ELAN_TOOLCHAIN="$(tr -d '[:space:]' < "$WORK/project/lean-toolchain")"
JOB="${SLURM_JOB_ID:-local-$$}"
# `python -m qed_leaf` puts the current directory first on sys.path: run from the checkout, never another copy
cd "$QEDLEAF"
SCRATCH="${QEDLEAF_SCRATCH:-${TMPDIR:-/tmp}}/qedleaf-$JOB"
OUT="$WORK/results/$JOB"
mkdir -p "$SCRATCH" "$OUT"

collect() {
  # everything small; the workspace and (unless asked) the exports stay in scratch, which is then removed
  if [ -d "$SCRATCH/runs" ]; then
    (cd "$SCRATCH/runs" && find . -type d -name work -prune -o -type f -print) | while read -r f; do
      case "$f" in *.ndjson) [ "${QEDLEAF_KEEP_EXPORTS:-0}" = 1 ] || continue ;; esac
      mkdir -p "$OUT/runs/$(dirname "$f")" && cp -p "$SCRATCH/runs/$f" "$OUT/runs/$f"
    done
  fi
  rm -rf "$SCRATCH"
}
trap collect EXIT

{
  echo "job $JOB on $(hostname) at $(date -u +%FT%TZ)"
  uname -r
  lscpu | grep -E 'Model name|^CPU\(s\)|Thread|Core|Socket'
  free -g | head -2
  df -h "$SCRATCH" | tail -1
  echo "toolchain $ELAN_TOOLCHAIN"
  echo "checker_jobs $QEDLEAF_CHECKER_JOBS"
  echo "nproc soft $NPROC_BEFORE -> $NPROC (hard $(ulimit -Hu)); lean_threads $QEDLEAF_LEAN_THREADS; virtual memory $(ulimit -v)"
  echo "pid_max $(cat /proc/sys/kernel/pid_max) threads-max $(cat /proc/sys/kernel/threads-max)" \
       "cgroup pids.max $(cat "/sys/fs/cgroup$(sed -n 's/^0:://p' /proc/self/cgroup)/pids.max" 2>/dev/null || echo n/a)"
  echo "qed_leaf $(git -C "$QEDLEAF" rev-parse HEAD) $(git -C "$QEDLEAF" status --porcelain | wc -l) uncommitted"
  echo "project $(git -C "$WORK/project" rev-parse HEAD)"
  echo "candidate $CANDIDATE ($(find "$CANDIDATE" -name '*.lean' | wc -l) .lean files)"
} > "$OUT/node.txt" 2>&1
# Stage what every `lean` process opens into node-local memory: the pinned packages (Mathlib's compiled files, on
# the cluster's network filesystem) and the Lean toolchain (in $HOME). The first full run spent 14 h at 173% CPU,
# 27% of it system time, opening these over Lustre and NFS. The profile names the packages relative to
# QEDLEAF_DEPS_DIR and the Gate verifies every pinned digest on the copies. QEDLEAF_STAGE=0 skips this.
if [ "${QEDLEAF_STAGE:-1}" != 0 ]; then
  STAGE="$SCRATCH/stage"
  mkdir -p "$STAGE/packages"
  t0=$(date +%s)
  TC_SRC="$(lean --print-prefix)"
  cp -a "$TC_SRC" "$STAGE/toolchain"
  (cd "$WORK/project/.lake/packages" && tar --exclude=.git -cf - .) | tar -C "$STAGE/packages" -xf -
  export QEDLEAF_DEPS_DIR="$STAGE/packages" QEDLEAF_TOOLCHAIN_ROOT="$STAGE/toolchain"
  echo "staged $(du -sh "$STAGE" | cut -f1) into node-local memory in $(( $(date +%s) - t0 )) s" >> "$OUT/node.txt"
else
  export QEDLEAF_DEPS_DIR="$WORK/project/.lake/packages"
fi
"$PY" -m qed_leaf sandbox probe > "$OUT/sandbox-probe.json" 2>&1
ABI="$("$PY" -c 'import ctypes; l=ctypes.CDLL(None, use_errno=True); print(l.syscall(444, None, 0, 1))')"
echo "landlock_abi $ABI" >> "$OUT/node.txt"
if [ "${ABI:-0}" -lt 4 ] 2>/dev/null; then
  echo "Landlock ABI ${ABI:-unknown} < 4 on $(hostname): the Gate cannot sandbox the build here" >&2
  exit 3
fi

TIME=()
[ -x /usr/bin/time ] && TIME=(/usr/bin/time -v -o "$OUT/time.txt")
if [ -n "${QEDLEAF_REPLAY_SHARDS:-}" ]; then
  # shellcheck disable=SC2086  # the variable is a space-separated list of files
  "${TIME[@]}" "$PY" -m qed_leaf replay-shards --profile "$ID" --protected "$WORK/gate/protected" --candidate "$CANDIDATE" \
    --output "$SCRATCH/runs" --memory-mb "${QEDLEAF_REPLAY_MEMORY_MB:-1250000}" \
    --import-level "${QEDLEAF_REPLAY_LEVEL:-private}" --shards $QEDLEAF_REPLAY_SHARDS \
    > "$OUT/summary.json" 2> "$OUT/verify.stderr"
  STATUS=$?
  echo "replay-shards exit $STATUS (0 every shard accepted, 2 otherwise)" | tee -a "$OUT/node.txt"
  exit $STATUS
fi
"${TIME[@]}" "$PY" -m qed_leaf verify --profile "$ID" --protected "$WORK/gate/protected" --candidate "$CANDIDATE" \
  --output "$SCRATCH/runs" > "$OUT/summary.json" 2> "$OUT/verify.stderr"
STATUS=$?
echo "verify exit $STATUS (0 passed, 1 failed, 2 inconclusive)" | tee -a "$OUT/node.txt"
exit $STATUS
