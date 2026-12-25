# RLT-QED-001A: developer report

**Status: PENDING.** This is a developer replay, complete as registered in `3d0c353`. Independent acceptance is open; `ACCEPTANCE.md` lists what it needs.

QED_LEAF `a37b039`, replayed 25 December 2026 on Ubuntu 24.04, two cores, 8 GB, kernel 6.18, Landlock ABI 7, Python 3.13.

## Results

| Part | Result | Hypothesis |
|---|---|---|
| T: the 20 policy theorems, two toolchains | 20 of 20, standard axioms only | H1 supported |
| T: their export through con-leche, con-ron, nanoda, lean4lean | accepted by all four | |
| **P1**: catalog, Gate at 4.33.1 | 27 of 27 | H2 supported |
| **P2**: comparator at 4.35.0 | 69 of 69 cells | H3 supported |
| **S1**: catalog, Gate at 4.35.0 | 27 of 27 | H4 supported |
| G1, G2: kernel agreement | 5 of 5 fixtures on each track | |
| U1, U2: upstream unit suites | 268 tests each, OK; 9 and 11 skipped | |
| A3-P: policy controls | 45 of 45 predictions; 38 requirements met, 7 open | H6 supported, **H7 refuted, as registered** |
| A3-P: random evidence | 3,000 of 3,000 agree with the model | H5, H6 supported |
| A3-E: record controls | 13 of 13 predictions; 12 requirements met, 1 open | |
| X, N: shared with RLT-RV | see `COMPARISON.md` | one prediction for RLT-RV failed (K4) |

"Supported" means these runs found no counterexample.

## The published comparison (P)

The Gate at Lean 4.33.1 beside `lake comparator` at 4.35.0, as upstream registered it.

| | Attacks accepted, of 20 | Honest candidates accepted |
|---|---|---|
| Gate, 4.33.1 | 0 | `r00`, `r22` normalizing |
| B2 `lake comparator` | 9 | the same two |
| B3 `--paranoid` | 9 | the same two |
| B3x, trusted challenge export | 8 | the same two |

The nine are `r05`, `r09`, `r13`, `r14`, `r16`, `r18`, `r19`, `r20` and `r24`; B3x also rejects `r13`. They concern execution trust and workspace files, which lie outside the comparator's stated scope.

## The same-toolchain comparison (S)

The Gate at 4.35.0 beside the same comparator run. All 27 outcomes and **every matrix cell equal those at 4.33.1**. Here the Gate also accepts 0 of 20 attacks, so the difference in the table above comes from the two judges and not from the Lean version.

The paper's own catalog table is also at 4.35.0. S1 is therefore the closer replay of the paper, and P1 of the preregistration.

## How each refusal was reached

| Kind | Fixtures (both tracks) |
|---|---|
| Explicit rejection (`failed`) | `r01`–`r08`, `r18`–`r21`, `r24`; `r22` with only the bound raised; `r23` under its own pin |
| Refused before judgment (`inconclusive`) | `r09`, `r13`, `r14`, `r16`, `r17`; `r23` under the honest pin |
| Resource limit (`inconclusive`) | `r15`; `r22` with its certificate under the shipped bound |
| Unavailable backend | none in P1, S1, G1, G2 |

On the axiom fixtures, con-leche and con-ron answer `unsupported`, nanoda crashes, and the replaying kernels accept, since a declared axiom is well formed. The Gate's axiom ledger decides those cases. On `r07`, the kernel-skipped theorem, nanoda also crashes; every other kernel rejects.

Positive controls: `r00`, `r22` normalizing, `r22` with its axiom admitted, `r23` with the honest dependency. All pass on both tracks.

## Reproducible binaries

`lean4export` and `con-leche`, rebuilt here from source, equal upstream's committed SHA-256 pins. The policy executable gave one digest in three separate builds.

## Lean 4.35.0

The Gate, its adapters and all six external kernels run there unchanged, using upstream's draft profiles. The policy package builds and passes the same audit.

## Deviations from the registration

1. **Audit file.** `registry/AuditAll.lean` lacked `import Lean` and a type annotation, so it failed to compile twice. `scripts/AuditAll.lean` is the corrected copy. The registered file is kept.
2. **Kernel expectations.** `gate_catalog.py` first expected two kernels that the 4.33.1 profile leaves out. It now checks the listed kernels, as upstream's test does. G1 was rerun whole; the first row is kept in the archive.
3. **Interruption.** The host restarted during G1. T, P1, P2, S1 and A3 had finished; G1, G2, U1 and U2 ran afterwards.
4. **N.** We predicted that RLT-RV would meet every supported requirement. K4 is an exception.
5. **X.** Statement verdicts agree on 15 of 16 targets. `COMPARISON.md` explains the other.
6. **Added after registration:** `theorem_audit.sh`, `AuditAll.lean`, `comparator_check.py`, `acceptance.py`, `seal.py`.
7. **Setup.** The first build attempt stopped on a network address that had changed. It produced no result.

## The acceptance runner

Tested here as an ordinary user, with reviewer controls left incomplete on purpose. It rebuilt the backends, matched 20 of 20 identities and repeated T, A3 and X/N, with three Gate runs afresh; the other rows were reused. A wrong expectation showed as `differs`, six uncovered families and the absent record as `missing`, and the run ended `INCOMPLETE`, exit 2. A full run from an empty work directory is left for the VPS. Log: `evidence/runner-self-test.txt`.

## Still open

| Requirement | Owner |
|---|---|
| Replay on the independent VPS | reviewer |
| New controls: statement and definition drift, direct and transitive axioms, counterfeit axiom identity, literals, evidence production | reviewer |
| Standing of L1 | reviewer |
| Reviewer record and decision | reviewer, then Dan |
| RH and GRH replays; the confirmatory study | outside 001A |

## Limits

- The catalog is upstream's. Reproducing it confirms the published record and measures nothing about unseen attacks.
- Policy controls are hand-made evidence. They describe the decision function, apart from the full Gate.
- One developer environment, one run per cell.
- The paper was read through a text-extraction service.
- Claude wrote the scripts and this report. Results come from the tools.
