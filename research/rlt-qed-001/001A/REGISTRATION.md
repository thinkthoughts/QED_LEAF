# RLT-QED-001A: registration

Registered 2026-12-24 (America/Denver), **before any experiment**. The commit that adds this file is the registration. Later changes are listed as deviations in `REPORT.md`; this file and `registry/` stay as committed.

## Pins

| Item | Pin |
|---|---|
| QED_LEAF, upstream and fork | `a37b03900e97f2b3c75c22b3fb2a0397b5b839b5` |
| Paper | arXiv 2612.17783v1 |
| RLT-RV, independently accepted | `ad867bc62f633a0ba8d419622093bab32484a012` (RV-005) |
| RLT-RV, frozen development candidate | `1b4ef3c50cbfa02b5714814b8f5ebe0acb38b18a` (RV-DEV-017) |
| Lean, published Gate track | 4.33.1, `819816b2e0a3bf405af45ae5c7af2491d8f5bee6` |
| Lean, comparator and same-toolchain track | 4.35.0, `eb6cafb7290e8bd5f2937522d8d804f58f02bafc` |
| Standalone tools | the commits in upstream's `scripts/provision-tools.sh` |

Upstream files and RLT-RV stay unchanged. Every addition is under `research/rlt-qed-001/001A/`. Replays use disposable clones.

## What upstream claims, by kind

| Kind | Content |
|---|---|
| Formally proved | 20 theorems about `decide : Profile → Evidence → Outcome` |
| Empirical, published | the attack catalog, 69 comparator cells, kernel agreement, the fidelity pilot, stage costs, the GRH and RH runs |
| Specified, unexecuted | the confirmatory study (`docs/preregistration/confirmatory-study.md`) |

The paper was read through a text-extraction service in two parts. Figures quoted from it are checked against the repository's own records where those exist.

## Hypotheses

| ID | Hypothesis | Refuted when |
|---|---|---|
| H1 | All 20 policy theorems build and rest only on `propext`, `Quot.sound`, `Classical.choice` | the count differs, or another axiom appears |
| H2 | The Gate reproduces every published catalog outcome at 4.33.1 | any outcome or decisive cell differs |
| H3 | All 69 comparator cells reproduce at 4.35.0 | any cell differs from upstream's registered prediction |
| H4 | The Gate gives the same catalog outcomes at 4.35.0 | any outcome differs |
| H5 | Python `passed` implies policy `passed` | one counterexample |
| H6 | The policy executable, the interpreted source and an independently written model agree | one difference |
| H7 | Inconsistent evidence never yields `passed` from the policy | any control in groups `inconsistent` or `disagreement` passes |

**H7 is expected to be refuted** at the policy level: reading `Decide.lean` predicts `passed` for D1, D3, K2, K3 and K4. The Gate's evidence writer keeps one row per checker and target, so these controls measure what the policy assumes of its producer. They say nothing on their own about the full Gate.

## Test matrix

| Part | What runs | Expected |
|---|---|---|
| T1 | build the policy at 4.33.1; enumerate its theorems from the environment (`registry/AuditAll.lean`) | 20 theorems, standard axioms |
| T2 | the same at 4.35.0 | the same |
| T3 | `leanchecker --fresh` at both versions; the 4.35.0 export through con-leche, con-ron, nanoda, lean4lean | accepted by each |
| U1, U2 | upstream's unit suite without `test_redteam`, on each track | pass; skips listed |
| **P1** | **published comparison, Gate side**: the catalog at 4.33.1, 27 runs | upstream's expected outcomes |
| **P2** | **published comparison, comparator side**: 23 fixtures × B2, B3, B3x at 4.35.0 | `registry/comparator-predictions.json` |
| **S1** | **same-toolchain comparison**: the catalog at 4.35.0, 27 runs, beside P2 | as P1 |
| G1, G2 | kernel agreement on five fixtures, each track | upstream's expectations |
| A3-P | 45 policy controls, plus 3,000 random evidence documents (seed 1224) | `registry/policy-controls.json` |
| A3-E | 13 record-identity and review controls | `registry/record-controls.json` |
| X | Gate exports read by RLT-RV's own reader, both pins | same axiom closures and statement verdicts |
| N | the policy controls as RLT-RV run statuses, both pins | requirement met on every supported control |

P and S are reported in separate tables and never pooled: P compares two judges at different Lean versions, S at one.

Honest controls: `r00_good`, `r22_bvdecide_normalize`, `r22` with its axiom admitted, `r23` with the honest dependency, H1–H5, E1, E12. Every hostile control names its honest pair in the registry.

## Reading a result

- `failed` or `rejected`: an explicit judgment against the submission.
- `inconclusive`, `unsupported`, `timeout`, `oom`, `crash`: the question stays open.
- `not-run`, missing binary: the backend was unavailable. It counts as neither agreement nor rejection.
- A comparator `okay` on an execution-trust or workspace fixture is a difference in scope.
- An RLT-RV input with no counterpart is `unsupported`, kept apart from defects.
- A mismatch is reported as a deviation. Predictions stay as registered.

## Observation L1: literals

Status: **UNVERIFIED**. Reading the source suggests that QED_LEAF's export reader records no dependency for a numeral or string literal. RV-DEV-018 records a similar limitation for RLT-RV. 001A may record what one parser function returns. Whether this can affect a verdict stays open until it is independently established, and no result here is to be cited as establishing it.

## Division of A3

| Family in the plan | 001A | Reserved for the reviewer (A7) |
|---|---|---|
| Missing, duplicated, inconsistent evidence | A3-P | |
| Stale results, altered identities | A3-P, A3-E | |
| Checker disagreement, incomplete replay | A3-P, G1, G2 | |
| Unbound reviewer approval; advice as authority | A3-P, A3-E | |
| Statement and definition drift | upstream's r06, r21 | new fixtures |
| Direct and transitive axioms | upstream's r01–r04, r08 | new fixtures |
| Counterfeit axiom identity; dependencies behind literals | | new fixtures |
| Interference with evidence production | upstream's r14, r18, r24 | new fixtures |

## Containment and limits

Catalog, comparator and unit runs use a non-root account, an empty environment (`env -i`), a network namespace without interfaces, and disposable clones. The Gate adds Landlock; the comparator adds bubblewrap. Only `setup.sh` uses the network.

Per step 600 s and 4,096 MB, the Gate profile's own limits. One Gate or comparator run at a time. At most 40 GB of disk and 10 hours in total. A backend whose build fails or exceeds 60 minutes is reported as unavailable. The RH and GRH replays are outside 001A.

## Acceptance

The **developer replay** is complete when T, P, S, A3 and the comparison have results, every deviation is explained or marked open, and the evidence is sealed with SHA-256.

**Acceptance of 001A** additionally needs, from an independent reviewer on the VPS:

1. the replay with genuine backends, matching the sealed results;
2. reviewer-authored controls for every family reserved above, with honest pairs;
3. a determination on L1;
4. a signed-off reviewer record.

Until all four exist the status is `PENDING`. No statement in this directory is an acceptance.

## AI involvement

Claude wrote this registration, the scripts and the reports. The verdicts come from Lean, the pinned checkers and deterministic scripts, which run without any AI model.
