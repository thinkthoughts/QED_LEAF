# QEDSoft × QED_LEAF

QEDSoft is a research prototype for verifier-guided autoformalization of RTL hardware: it generates Lean 4 proof
contracts from a hardware design and accepts a result only through an external *formal-tool adapter*. Its status
vocabulary is fail-closed: `PROVED` is the only accepted status, `UNVERIFIED` means a requested check did not run,
and `BLOCKED` means conversion, coverage, alignment or pins are incomplete. `qed-leaf adapt qedsoft` is such an
adapter: it runs QED_LEAF's analyzer on the generated Lean and reports in QEDSoft's vocabulary.

## Status mapping

| QED_LEAF | QEDSoft | when |
|---|---|---|
| `passed` | `PROVED` | every required checker accepted every target |
| `failed` | `BLOCKED` | an authoritative checker rejected (sorry, forbidden axiom, wrong statement) |
| `inconclusive` | `UNVERIFIED` | a check did not run (timeout, crash, missing tool) |
| `inconclusive` for a *configuration* reason | `BLOCKED` | toolchain pin, dependency digest, missing protected spec, snapshot limits: re-running cannot change these |

## Usage

```bash
# analyze generated Lean and translate the result
qed-leaf adapt qedsoft --source <generated-lean-dir> --policy examples/rtl-hardware/qed-leaf-policy.json --output .qed-leaf
# or translate an existing analyzer report
qed-leaf adapt qedsoft --report .qed-leaf/reports/<id>.json
```

The command prints one JSON document and exits 0 only for `PROVED` (2 otherwise). The document carries what a
proof manifest needs: `status`, `qedleaf_outcome`, `reason`, `failed_checks`, `targets`, `toolchain`, and
`evidence` with the report id (its content address), the axiom closure of every target, every pattern-permitted
axiom with the trust the policy declared, and `mathematical_fidelity`, which stays `review-pending`: `PROVED` is a
formal-verification verdict only.

## Why `bv_decide` needs the adapter

QEDSoft's dependency note says `bv_decide` "is not native_decide". That is true of the mechanism, but a
`bv_decide` proof that reaches the SAT solver depends on `<target>._native.bv_decide.ax_*`, a per-declaration
axiom in the same trust class: compiled code (the verified LRAT checker) that the kernel takes on faith. A proof
that `bv_normalize` closes has no such axiom. Only the axiom closure tells the two apart, which is why the adapter,
not the generator, decides.

`examples/rtl-hardware/` shows both policies on three contracts (`candidate/BvContracts.lean`): `p1` (parity of a
product on `BitVec 8`) and `p2` (`x * 3 = x + (x <<< 1)` on `BitVec 16`) need the SAT solver; `n1`
(`x &&& x = x`) closes by normalisation.

| policy | result | why |
|---|---|---|
| `qed-leaf-policy.json` | `PROVED` | permits exactly `{target}._native.bv_decide.*`, scoped to each target, with the trust stated; `p1` and `p2` are recorded as declared trust, `n1` has none |
| `qed-leaf-policy.strict.json` | `BLOCKED` (`axiom-policy`) | refuses the native axiom family; `p1` and `p2` fail |

Observed on 2026-10-26 (analyzer, Lean 4.33.1, Windows).

## Analyzer and Gate

The adapter runs the analyzer, which reads axiom closures through its own Lean adapter. The sandboxed Gate reads
them from a `lean4export` export instead, and the export of a SAT-path `bv_decide` proof carries the verified
checker and bit-blaster it refers to: about 82 MB, measured with Lean 4.35's `leanexport`, against the shipped
profiles' 16 MiB output bound. Under the Gate such proofs are therefore `inconclusive` until a profile written
for this work raises `limits.output_bytes`; see `docs/milestones/M11.md`.

## Status of the QEDSoft side

QEDSoft's main branch defines the status vocabulary and the `bv_decide` dependency note; it does not yet invoke
this adapter. The contract is implemented here, in `qed_leaf/integrations/qedsoft.py`, and tested in this
repository's suite.
