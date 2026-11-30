#!/usr/bin/env bash
#SBATCH --job-name=comparator
#SBATCH --nodes=1
#SBATCH --exclusive
#SBATCH --mem=0
#SBATCH --time=48:00:00
#SBATCH --output=comparator-%j.out
#
# The baseline: the toolchain's own `lake comparator` on the same project, on the same node type, run the way
# the project's README tells a reader to check it (Mathlib's cache, everything of the project built from source,
# bubblewrap sandbox). Usage: sbatch [--partition=…] scripts/hpc/comparator.sbatch <work-dir>
#
# It works on a fresh clone in node-local scratch, so <work-dir>/project keeps no build tree of its own (the
# Gate's preparation refuses one). Mathlib's packages are linked from <work-dir>/project, read only.
set -uo pipefail
WORK="$(realpath "${1:?work dir}")"
export ELAN_HOME="${ELAN_HOME:-$HOME/.elan}"
export PATH="$ELAN_HOME/bin:$PATH"
JOB="${SLURM_JOB_ID:-local-$$}"
SCRATCH="${QEDLEAF_SCRATCH:-${TMPDIR:-/tmp}}/comparator-$JOB"
OUT="$WORK/results/comparator-$JOB"
mkdir -p "$SCRATCH" "$OUT"
trap 'rm -rf "$SCRATCH"' EXIT

command -v bwrap >/dev/null || { echo "bubblewrap (bwrap) is not installed on $(hostname); lake comparator needs it" >&2; exit 3; }
{ echo "job $JOB on $(hostname) at $(date -u +%FT%TZ)"; uname -r; lscpu | grep -E 'Model name|^CPU\(s\)'; free -g | head -2
  cat /proc/sys/user/max_user_namespaces; bwrap --version; } > "$OUT/node.txt" 2>&1

# a plain copy of the checked-out tree (no git: a local clone of a partial clone may want the network)
mkdir -p "$SCRATCH/project"
tar -C "$WORK/project" --exclude=./.lake --exclude=./.git -cf - . | tar -C "$SCRATCH/project" -xf -
echo "project $(git -C "$WORK/project" rev-parse HEAD)" >> "$OUT/node.txt"
cd "$SCRATCH/project"
# the same staging as gate.sbatch, so the head-to-head compares checkers, not filesystems: the packages (with their
# .git, which the project's git-type manifest consults) and the toolchain, in node-local memory
t0=$(date +%s)
mkdir -p .lake
cp -a "$WORK/project/.lake/packages" .lake/packages
TC_SRC="$(ELAN_TOOLCHAIN="$(tr -d '[:space:]' < lean-toolchain)" lean --print-prefix)"
cp -a "$TC_SRC" "$SCRATCH/toolchain"
export PATH="$SCRATCH/toolchain/bin:$PATH"
echo "staged packages and toolchain in $(( $(date +%s) - t0 )) s" >> "$OUT/node.txt"
export LAKE_ARTIFACT_CACHE=false LEAN_ABORT_ON_PANIC=1
lake --version >> "$OUT/node.txt"
TIME=()
[ -x /usr/bin/time ] && TIME=(/usr/bin/time -v -o "$OUT/time.txt")
"${TIME[@]}" lake comparator > "$OUT/comparator.stdout" 2> "$OUT/comparator.stderr"
STATUS=$?
echo "lake comparator exit $STATUS (0 okay, 1 rejected, 2 setup error)" | tee -a "$OUT/node.txt"
exit $STATUS
