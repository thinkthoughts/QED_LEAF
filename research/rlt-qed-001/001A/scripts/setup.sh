#!/usr/bin/env bash
# Build the disposable replay tree and the pinned backends. Needs the network; every later step runs without it.
#   setup.sh <source-repo> <work-dir>     (non-root, elan with 4.33.1 and 4.35.0 installed)
set -euo pipefail
SRC=$1; W=$2; PIN=a37b03900e97f2b3c75c22b3fb2a0397b5b839b5; mkdir -p "$W"
for v in 4.33.1 4.35.0; do
  R="$W/repo-$v"; T="$W/tools-$v"; TC="leanprover/lean4:v$v"
  [ -d "$R" ] || { git clone -q "$SRC" "$R"; git -C "$R" checkout -q --detach "$PIN"; }
  mkdir -p "$T/bin"
  if [ ! -x "$T/bin/qedleaf-policy" ]; then (cd "$R/policy" && lake +leanprover/lean4:v4.33.1 build && cp .lake/build/bin/qedleaf-policy "$T/bin/"); fi
  ELAN_TOOLCHAIN=$TC "$R/scripts/provision-tools.sh" "$T" --kernels --toolchain "$TC"
  cp -n "$R/protected/index.json" "$W/index-committed-$v.json" || true
  ver=1; prof="standalone conleche-pilot kernels paranoid"; [ $v = 4.33.1 ] && { ver=2; prof="standalone conleche-pilot kernels"; }
  for p in $prof; do
    x=""; case $p in kernels|paranoid) x=--allow-missing;; esac
    (cd "$R" && ELAN_TOOLCHAIN=$TC python3 -m qed_leaf profile pin "profiles/drafts/lean-$v-$p.draft.json" --out "protected/profiles/lean-$v-$p.v$ver.json" --spec-dir protected/specs/pilot --tools-dir "$T/bin" --force $x &&
      python3 -m qed_leaf index update --profile "protected/profiles/lean-$v-$p.v$ver.json" --index protected/index.json)
  done
done
echo SETUP-DONE
