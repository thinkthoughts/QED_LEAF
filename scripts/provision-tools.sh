#!/usr/bin/env bash
# Reproduce the standalone tools pinned by the Lean 4.33.1 profiles.
# Usage: scripts/provision-tools.sh <tools-dir> [--kernels]
# Requires: elan with leanprover/lean4:v4.33.1 installed (or linked), git; --kernels additionally needs cargo (nanoda).
set -euo pipefail
TOOLS="${1:?tools dir}"
KERNELS="${2:-}"
mkdir -p "$TOOLS/src" "$TOOLS/bin"
LEAN4EXPORT_COMMIT=15f6055e299ad5b89345e533cc2192f4cc00f659  # lean4export "bump toolchain to v4.33.0"
NANODA_COMMIT=735733408022619f5ccf2133e34dd002e8ae861c      # nanoda_lib master, 2026-10-12 (bin: nanoda_bin)
LEAN4LEAN_COMMIT=67f63b0c818920dfaed2ad07ccff187a6a8fe1e3   # lean4lean master, 2026-10-10 (lean-toolchain v4.33.0-rc2)
cd "$TOOLS/src"
[ -d lean4export ] || git clone https://github.com/leanprover/lean4export.git
cd lean4export && git fetch -q && git checkout -q "$LEAN4EXPORT_COMMIT"
elan override set leanprover/lean4:v4.33.1
lake build lean4export
cp .lake/build/bin/lean4export "$TOOLS/bin/lean4export"
cd "$TOOLS/src"
if [ "$KERNELS" = "--kernels" ]; then
  # Independent kernels (`role: kernel` checkers). The profile pins each binary's digest, so a different build is a
  # manifest problem, never a silent change. Each is pinned to a commit; a kernel that fails to build leaves its
  # binary absent, which the manifest reports (inconclusive), so the other tools are still provisioned.
  [ -d nanoda_lib ] || git clone https://github.com/ammkrn/nanoda_lib.git
  (cd nanoda_lib && git fetch -q && git checkout -q "$NANODA_COMMIT" && cargo build --release \
     && cp target/release/nanoda_bin "$TOOLS/bin/nanoda") || echo "WARNING: nanoda did not build"
  [ -d lean4lean ] || git clone https://github.com/digama0/lean4lean.git
  (cd lean4lean && git fetch -q && git checkout -q "$LEAN4LEAN_COMMIT" && elan override set leanprover/lean4:v4.33.1 \
     && lake build lean4lean && cp .lake/build/bin/lean4lean "$TOOLS/bin/lean4lean") || echo "WARNING: lean4lean did not build"
fi
sha256sum "$TOOLS"/bin/*
echo "Now pin a profile against these digests: qed-leaf profile pin <draft> --tools-dir $TOOLS/bin"
