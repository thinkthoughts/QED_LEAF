#!/usr/bin/env bash
# Reproduce the standalone tools pinned by the profiles of one toolchain family.
# Usage: scripts/provision-tools.sh <tools-dir> [--kernels] [--toolchain leanprover/lean4:v4.33.1|v4.35.0|v4.37.0-rc1]
#
#   v4.33.1  lean4export (the exporter) and con-leche; --kernels adds nanoda, lean4lean and con-ron (cargo).
#   v4.35.0  the toolchain bundles leanexport, leanchecker-paranoid, con-leche, con-ron, nanoda_bin and lean4lean,
#            so nothing is built for them; --kernels builds lean-inductive-models (ind-models).
#   v4.37.0-rc1  bundles the same set as v4.35.0 (leanexport 3.1.0, format 3.1.0); --kernels builds ind-models
#            under this toolchain from the same upstream commit (whose own pin is v4.35.0-rc3).
#
# Requires: elan with the toolchain installed (or linked), git; --kernels additionally needs cargo (Rust tools).
# The profile pins each binary's digest, so a different build is a manifest problem, never a silent change. A
# tool that fails to build leaves its binary absent, which the manifest reports (inconclusive) while the others
# are still provisioned.
set -euo pipefail
TOOLS="${1:?tools dir}"
shift
KERNELS=""
TOOLCHAIN="leanprover/lean4:v4.33.1"
while [ $# -gt 0 ]; do
  case "$1" in
    --kernels) KERNELS=1; shift ;;
    --toolchain) TOOLCHAIN="${2:?toolchain}"; shift 2 ;;
    *) echo "unknown argument $1" >&2; exit 2 ;;
  esac
done
mkdir -p "$TOOLS/src" "$TOOLS/bin"
LEAN4EXPORT_COMMIT=15f6055e299ad5b89345e533cc2192f4cc00f659  # lean4export "bump toolchain to v4.33.0"
CON_LECHE_COMMIT=c431b1ca1b7a93486dd3e0440d3ee82abe90ccd0    # con-leche research pin (lean-toolchain v4.33.0)
NANODA_COMMIT=735733408022619f5ccf2133e34dd002e8ae861c      # nanoda_lib master, 2026-10-12 (bin: nanoda_bin)
LEAN4LEAN_COMMIT=67f63b0c818920dfaed2ad07ccff187a6a8fe1e3   # lean4lean master, 2026-10-10 (lean-toolchain v4.33.0-rc2)
CON_RON_COMMIT=ed864143e0b0d8a7a5d2d4b6f6f9c0d1e2a3b4c5     # placeholder; replaced below from the pinned tag
CON_RON_COMMIT=ed86414                                      # con-ron, the Lean Kernel Arena's commit (2026-10-24)
IND_MODELS_COMMIT=86caadd                                   # lean-inductive-models (lean-toolchain v4.35.0-rc3)

build_with_toolchain() {   # <dir> <toolchain> <lake args...>: build a Lean project under an explicit toolchain
  # the `+toolchain` override beats both the project's lean-toolchain file and ELAN_TOOLCHAIN
  local dir="$1" tc="$2"; shift 2
  (cd "$dir" && echo "$tc" > lean-toolchain && lake "+$tc" build "$@")
}

cd "$TOOLS/src"
case "$TOOLCHAIN" in
  leanprover/lean4:v4.33.1)
    [ -d lean4export ] || git clone https://github.com/leanprover/lean4export.git
    (cd lean4export && git fetch -q && git checkout -q "$LEAN4EXPORT_COMMIT")
    build_with_toolchain lean4export "$TOOLCHAIN" lean4export
    cp lean4export/.lake/build/bin/lean4export "$TOOLS/bin/lean4export"
    [ -d con-leche ] || git clone https://github.com/leanprover/con-leche.git
    (cd con-leche && git fetch -q && git checkout -q "$CON_LECHE_COMMIT")
    build_with_toolchain con-leche "$TOOLCHAIN" con-leche
    cp con-leche/.lake/build/bin/con-leche "$TOOLS/bin/con-leche"
    if [ -n "$KERNELS" ]; then
      [ -d nanoda_lib ] || git clone https://github.com/ammkrn/nanoda_lib.git
      (cd nanoda_lib && git fetch -q && git checkout -q "$NANODA_COMMIT" && cargo build --release \
         && cp target/release/nanoda_bin "$TOOLS/bin/nanoda") || echo "WARNING: nanoda did not build"
      [ -d lean4lean ] || git clone https://github.com/digama0/lean4lean.git
      (cd lean4lean && git fetch -q && git checkout -q "$LEAN4LEAN_COMMIT") \
         && build_with_toolchain lean4lean "$TOOLCHAIN" lean4lean \
         && cp lean4lean/.lake/build/bin/lean4lean "$TOOLS/bin/lean4lean" || echo "WARNING: lean4lean did not build"
      # con-ron reads lean4export's NDJSON (format 3.1.0) and needs no Lean toolchain of its own
      [ -d con-ron ] || git clone https://github.com/leanprover/con-ron.git
      (cd con-ron && git fetch -q && git checkout -q "$CON_RON_COMMIT" && cargo build --release -p con-ron \
         && cp target/release/con-ron "$TOOLS/bin/con-ron") || echo "WARNING: con-ron did not build"
    fi
    ;;
  leanprover/lean4:v4.35.0|leanprover/lean4:v4.37.0-rc1)
    echo "$TOOLCHAIN bundles leanexport, leanchecker-paranoid, con-leche, con-ron, nanoda_bin and lean4lean; nothing to build for them"
    if [ -n "$KERNELS" ]; then
      [ -d lean-inductive-models ] || git clone https://github.com/nomeata/lean-inductive-models.git
      (cd lean-inductive-models && git fetch -q && git checkout -q "$IND_MODELS_COMMIT") \
         && build_with_toolchain lean-inductive-models "$TOOLCHAIN" lean-inductive-models \
         && cp lean-inductive-models/.lake/build/bin/lean-inductive-models "$TOOLS/bin/ind-models" \
         || echo "WARNING: lean-inductive-models did not build"
    fi
    ;;
  *) echo "no provisioning recipe for $TOOLCHAIN" >&2; exit 2 ;;
esac
sha256sum "$TOOLS"/bin/* 2>/dev/null || true
echo "Now pin a profile against these digests: qed-leaf profile pin <draft> --tools-dir $TOOLS/bin"
