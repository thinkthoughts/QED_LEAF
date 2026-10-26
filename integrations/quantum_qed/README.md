# Quantum_QED × QED_LEAF

Quantum_QED (RQCERT) is a research prototype for quantum error correction. For a chosen code, noise envelope,
decoder and threshold it computes a logical-error upper bound and writes a specification-bound certificate,
including a Lean 4 file whose theorems re-derive the certificate's numbers inside the kernel. QED_LEAF is the
release gate for that Lean file: it decides whether a generated certificate may be released, by checking it
against a protected specification that the generator cannot edit.

## Why a gate is needed

A generator that writes both the claim and its proof can always pass itself: it could weaken a statement,
redefine a term the statement uses, or prove something with an axiom. The protected specification fixes the
definitions and the theorem statements; only the proofs, and the data declarations named as holes, may differ
from it.

## The live integration

It lives in the Quantum_QED repository, in `verification/qed-leaf/`:

| file | role |
|---|---|
| `protected/RQCertCertificate.lean` | the fixed specification: definitions and ten theorem statements, no proofs |
| `candidate/RQCertCertificate.lean` | a generated certificate, written by the engine (`npm run lean:emit`) |
| `qed-leaf-policy.json` | targets, holes, `permitted_axioms: ["propext"]`, toolchain `leanprover/lean4:v4.33.1` |

What each check pins:

| check | what it pins |
|---|---|
| `definition-hole` | every definition in `RQCert.Spec.*` is identical to the protected copy; the certificate data in `RQCert.Certificate.*` (parity checks, witnesses, budgets, sample counts, bounds) are declared holes and may differ |
| `statement-match` | the ten theorem statements are exactly the protected ones; only the proofs vary |
| `axiom-policy` | `propext` only; `sorryAx`, `native_decide`, `bv_decide`'s native axiom and any declared `axiom` are refused |
| `vacuity-probe` | flags statements that hold for uninteresting reasons, such as contradictory hypotheses |

The ten theorems state that the code is CSS (`H_X H_Zᵀ = 0` over GF(2)), that the distance witness is a nontrivial
logical operator of the claimed weight, that the evaluated physical rate covers the channel, that the exported
fault-tail budget is at least the exact binomial tail, that the logical-risk bound is exactly the capped union
bound, that the recorded accept/reject decision follows from the arithmetic, that the sampled one-sided upper
limit satisfies its inequality for the recorded sample, a digitized-GKP rate bound, and, for small codes, a distance
lower bound enumerated inside the kernel. Everything is core Lean 4: no Mathlib, no `native_decide`, and
probabilities as exact fractions, so the kernel re-derives the numbers instead of trusting the code that produced
them.

## What `passed` means, and what it does not

`passed` means that the certificate file states exactly the protected theorems and that their proofs use only
`propext`. It does not establish:

- that a large code's distance is exactly the claimed value: the witness proves `d ≤ w`, and the in-kernel lower
  bound reaches only small codes;
- the channel (CPTP) semantics, which stay numerical, in the engine;
- that the samples were drawn honestly, which rests on the engine's seed discipline and replay, not on a theorem;
- that the protected specification captures the intended mathematics: every report keeps
  `mathematical_fidelity: review-pending` until a person records a review (`qed-leaf review`).

The advisory checks are not a completeness argument either. Semantic mutation and the vacuity probe catch the
weaknesses they are designed for. On one Quantum_QED theorem (an earlier `exported_union_bound`, which checked only
`bound ≤ Σ parts`, a property an under-reported bound also has) the mutation probe did not distinguish the weak
statement from the correct one; it was found by reading the statement against the soundness argument. Counterfeit certificates rejected by the red team show
that the tested changes are caught, not that every incorrect certificate would be.

The recorded runs are analyzer runs (`--local-trust`): unsandboxed and unsigned. Sandboxed, signed Gate runs are
not yet part of this integration.

## The example in this repository

`examples/quantum-arithmetic/` is a frozen copy of the earlier arithmetic certificate
(`lean/RQCert/ArithmeticCertificate.lean` in Quantum_QED): three theorem targets over core-Lean `Nat` arithmetic,
checked under the strictest policy QED_LEAF can express, `permitted_axioms: []`.

```bash
python -m qed_leaf analyze --source examples/quantum-arithmetic/candidate \
  --protected examples/quantum-arithmetic/protected \
  --policy examples/quantum-arithmetic/qed-leaf-policy.json --output .qed-leaf --local-trust
```

Observed on 2026-10-26 (analyzer, Lean 4.33.1, Windows): `passed`; every target's axiom closure is empty, and
`lean-build`, `sorry-free`, `axiom-policy`, `statement-match`, `definition-hole`, `protected-audit`,
`vacuity-probe` and `target-exists` pass for all three targets; `mathematical_fidelity` is `review-pending`.

## CI

`qed-leaf.yml` is a workflow template for the consuming repository. It emits the candidate, checks out QED_LEAF
at a pinned revision, runs the analyzer against the consumer's own protected specification and policy, fails the
build on anything but `passed`, and uploads the report. The gate is a trusted component, so its version is an
input of the decision: pin a commit, and move the pin deliberately, together with a recorded run, never by
following a branch.
