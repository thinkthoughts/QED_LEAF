#!/usr/bin/env bash
# Prepare a Gate run of a comparator-configured Lean project. Run it on an HPC *login* node: it is the only
# step that needs the network, and it builds nothing of the project itself.
#
# Usage: scripts/hpc/prepare_login.sh <work-dir> <project-git-url> <commit> [<spec-name>] [<subdir>]
#   e.g. scripts/hpc/prepare_login.sh /scratch/$USER/rh https://github.com/leanprover-community/riemann-hypothesis \
#          91b273530883b723ef4422436e0dc3557749325a rh
#   <subdir>: the Lake project is a folder of the repository (lsernau/grh-lean: grh, grh-compact). The repository
#   is cloned to <work-dir>/repo, and <work-dir>/project links to the folder.
# Environment: QEDLEAF_MEMORY_MB (per process, default 65536); QEDLEAF_REPLAY_JOBS (Lean's replay module by module in
#   this many processes instead of `leanchecker --fresh`; scripts/from_comparator.py --replay-jobs);
#   QEDLEAF_REPLAY_MEMORY_MB (each replay process's own limit, below QEDLEAF_MEMORY_MB, so a runaway module fails fast);
#   QEDLEAF_REPLAY_FALLBACK=exported (a module the kernel gave up on is replayed against the compiler's view of its
#   imports; the evidence says which); QEDLEAF_DROP_CHECKERS=lean4lean,leanchecker-paranoid (advisory rows to leave out)
#
# Leaves under <work-dir>:
#   project/     the checkout at <commit>, its dependencies fetched; Mathlib's compiled files only, never the
#                project's own (the Gate must build the candidate from source)
#   tools/bin/   qedleaf-policy (the Lean release decision); every checker is bundled with the toolchain
#   gate/        scripts/from_comparator.py's protected root and candidate, with the profile pinned here
# and prints the sbatch line for scripts/hpc/gate.sbatch.
set -euo pipefail
WORK="$(realpath -m "${1:?work dir}")"
URL="${2:?project git url}"
COMMIT="${3:?commit}"
SPEC="${4:-project}"
SUBDIR="${5:-}"
QEDLEAF="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PYTHON:-python3}"
"$PY" -c 'import sys; assert sys.version_info >= (3, 11), "QED_LEAF needs Python 3.11+"'
mkdir -p "$WORK/tools/bin" "$WORK/.cache"
# elan may live outside a small $HOME (export ELAN_HOME before running, and keep it for the jobs)
export ELAN_HOME="${ELAN_HOME:-$HOME/.elan}"
export PATH="$ELAN_HOME/bin:$PATH"
# Mathlib's download cache (several GB) goes to the work dir, not $HOME
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$WORK/.cache}" MATHLIB_CACHE_DIR="${MATHLIB_CACHE_DIR:-$WORK/.cache/mathlib}"
export PYTHONPATH="$QEDLEAF" PYTHONIOENCODING=utf-8

echo "== 1. elan"
if ! command -v elan >/dev/null; then
  curl -sSfL https://raw.githubusercontent.com/leanprover/elan/master/elan-init.sh -o "$WORK/elan-init.sh"
  sh "$WORK/elan-init.sh" -y --default-toolchain none
fi

echo "== 2. the project at $COMMIT"
CLONE="$WORK/project"
[ -z "$SUBDIR" ] || CLONE="$WORK/repo"
[ -d "$CLONE/.git" ] || git clone --filter=blob:none "$URL" "$CLONE"
git -C "$CLONE" fetch -q origin "$COMMIT" 2>/dev/null || true
git -C "$CLONE" checkout -q --detach "$COMMIT"
if [ -n "$SUBDIR" ]; then
  [ -f "$CLONE/$SUBDIR/lakefile.toml" ] || { echo "$SUBDIR is not a Lake project at $COMMIT" >&2; exit 1; }
  ln -sfn "repo/$SUBDIR" "$WORK/project"
fi
TOOLCHAIN="$(tr -d '[:space:]' < "$WORK/project/lean-toolchain")"
TAG="${TOOLCHAIN#leanprover/lean4:v}"
ID="lean-$TAG-$SPEC"
# elan's proxies honour ELAN_TOOLCHAIN over the project's lean-toolchain file. Left over from preparing another
# project in the same shell, it built this project's dependencies with the wrong Lean (2026-11-29: Mathlib's cache
# tool for a 4.35.0 project built with 4.37.0-rc1 and failed). The project's toolchain wins from here on; the policy
# and the provisioned tools pass theirs explicitly (`lake +toolchain`).
export ELAN_TOOLCHAIN="$TOOLCHAIN"
elan toolchain install "$TOOLCHAIN"
elan toolchain install "$(tr -d '[:space:]' < "$QEDLEAF/policy/lean-toolchain")"

echo "== 3. dependencies (never the project's own cache)"
(
  cd "$WORK/project"
  export LAKE_ARTIFACT_CACHE=false
  [ ! -e .lake/build ] || { echo "the project's own build tree exists ($WORK/project/.lake/build); remove it" >&2; exit 1; }
  if grep -q '"name": "mathlib"' lake-manifest.json; then
    MATHLIB_CACHE_GET_URL="${MATHLIB_CACHE_GET_URL:-https://cache.mathlib.org/mathlib4}" lake exe mathlib/cache get
  else
    lake env true
  fi
  # the Gate pins every linked package by the digest of its build tree: build any package that has none
  for d in .lake/packages/*/; do
    n="$(basename "$d")"
    [ -d "$d.lake/build/lib/lean" ] || lake build "$n"
  done
  [ ! -e .lake/build ] || { echo "a dependency step built project files ($WORK/project/.lake/build); refusing" >&2; exit 1; }
)

echo "== 4. QED_LEAF's tools"
( cd "$QEDLEAF/policy" && lake "+$(tr -d '[:space:]' < lean-toolchain)" build && cp .lake/build/bin/qedleaf-policy "$WORK/tools/bin/" )
"$QEDLEAF/scripts/provision-tools.sh" "$WORK/tools" --toolchain "$TOOLCHAIN"
export QEDLEAF_TOOLS_DIR="$WORK/tools/bin"

echo "== 5. trusted workspace, candidate and profile draft"
# `python -m qed_leaf` puts the current directory first on sys.path: run from this checkout, never another copy
cd "$QEDLEAF"
[ ! -e "$WORK/gate" ] || { echo "$WORK/gate exists; move it away to regenerate" >&2; exit 1; }
"$PY" "$QEDLEAF/scripts/from_comparator.py" --project "$WORK/project" --commit "$COMMIT" --out "$WORK/gate" --spec "$SPEC" \
  --memory-mb "${QEDLEAF_MEMORY_MB:-65536}" --replay-jobs "${QEDLEAF_REPLAY_JOBS:-0}" \
  --replay-memory-mb "${QEDLEAF_REPLAY_MEMORY_MB:-0}" --replay-fallback "${QEDLEAF_REPLAY_FALLBACK:-none}" \
  --drop "${QEDLEAF_DROP_CHECKERS:-}"

echo "== 5b. warm the pinned dependencies"
# The Gate links the pinned packages read-only. On first use Lake writes a few bookkeeping files into them (e.g.
# proofwidgets/widget/package-lock.json.hash), which the sandbox then refuses (first cluster rehearsal: EACCES,
# inconclusive). None is an artifact the pinned digest covers (.olean/.olean.private/.olean.server/.ilean/.ir), so
# build the trusted challenge once here, outside the sandbox, in a workspace laid out as the Gate lays it out.
CHALLENGE="$("$PY" -c 'import json, sys; print(json.load(open(sys.argv[1]))["challenge_module"])' "$WORK/project/comparator.json")"
WARM="$WORK/warm"
rm -rf "$WARM" && mkdir -p "$WARM/.lake/packages"
cp "$WORK/gate/protected/specs/$SPEC/"* "$WARM/"
for d in "$WORK/project/.lake/packages/"*/; do ln -s "${d%/}" "$WARM/.lake/packages/$(basename "$d")"; done
( cd "$WARM" && LAKE_ARTIFACT_CACHE=false lake build "$CHALLENGE" )
rm -rf "$WARM"        # removes the links, never what they point to

echo "== 6. pin the profile against this machine's binaries"
export ELAN_TOOLCHAIN="$TOOLCHAIN"
# the profile names the packages relative to this directory; the job verifies them again in its node-local copy
export QEDLEAF_DEPS_DIR="$WORK/project/.lake/packages"
mkdir -p "$WORK/gate/protected/profiles"
"$PY" -m qed_leaf profile pin "$WORK/gate/protected/$ID.draft.json" --out "$WORK/gate/protected/profiles/$ID.v1.json" \
  --spec-dir "$WORK/gate/protected/specs/$SPEC" --tools-dir "$QEDLEAF_TOOLS_DIR"
"$PY" -m qed_leaf index update --profile "$WORK/gate/protected/profiles/$ID.v1.json" --index "$WORK/gate/protected/index.json"
"$PY" -m qed_leaf manifest verify --profile "$WORK/gate/protected/profiles/$ID.v1.json" \
  --index "$WORK/gate/protected/index.json" --tools-dir "$QEDLEAF_TOOLS_DIR" > "$WORK/gate/manifest-login.json" \
  && echo "manifest: ok" || echo "manifest: problems (see $WORK/gate/manifest-login.json); the compute node re-checks"

cat <<EOF

ready. Submit (add --partition/--account as your cluster requires):
  sbatch scripts/hpc/gate.sbatch $WORK $ID $QEDLEAF
and, for the comparator head-to-head on the same node type:
  sbatch scripts/hpc/comparator.sbatch $WORK
EOF
