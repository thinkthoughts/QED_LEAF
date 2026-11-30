#!/usr/bin/env bash
# A rehearsal candidate for the Riemann Hypothesis Gate run: the development's own `Statements.lean` and a
# `Main.lean` stating the five targets with `sorry`, both in the module system as the development is. Run the
# Gate on it before the long job: it exercises the sandbox, Mathlib linking, both exports, the independent kernels
# and definition-hole (module-system `Statements` against the non-module challenge) in an hour or two, and the
# verdict must be `failed` (sorryAx), with statement-match and definition-hole accepted.
#
# Usage: scripts/hpc/rh_smoke_candidate.sh <work-dir>      (writes <work-dir>/smoke-candidate)
set -euo pipefail
WORK="$(realpath "${1:?work dir}")"
OUT="$WORK/smoke-candidate"
[ ! -e "$OUT" ] || { echo "$OUT exists" >&2; exit 1; }
mkdir -p "$OUT"
cp "$WORK/gate/candidate/Statements.lean" "$OUT/Statements.lean"
cat > "$OUT/Main.lean" <<'EOF'
module

public import Statements
public import Mathlib.NumberTheory.LSeries.RiemannZeta

@[expose] public section

/-! Rehearsal only: the five targets of the Riemann Hypothesis development, every proof `sorry`. -/

theorem LFunction_ne_zero_of_half_lt_re : DirichletLNonvanishingRightOfHalf := sorry

theorem riemannHypothesis : RiemannHypothesis := sorry

theorem riemannZeta_eq_zero_re : RiemannZetaZerosOnLine := sorry

theorem LFunction_eq_zero_re : DirichletLZerosOnLine := sorry

theorem LFunction_eq_zero_re_of_isPrimitive : PrimitiveDirichletLZerosOnLine := sorry
EOF
echo "wrote $OUT (Statements.lean from the development, Main.lean with five sorry targets)"
