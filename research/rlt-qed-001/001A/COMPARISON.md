# RLT-QED-001A: QED_LEAF and RLT-RV

QED_LEAF `a37b039`. RLT-RV at two pins, kept apart: **RV-005** (`ad867bc`, independently accepted) and **RV-DEV-017** (`1b4ef3c`, a frozen development candidate awaiting acceptance).

The two systems answer different questions. QED_LEAF asks whether one Lean development may be released under one profile, and gathers the evidence itself. RLT-RV asks which registered requirements have been independently established, whoever submitted the claims. The table records capability at the pins.

| Criterion | QED_LEAF | RLT-RV, RV-005 | RV-DEV-017 |
|---|---|---|---|
| Kernel acceptance | builds and replays in one pipeline; required | registered checks run Lean, RLT or a command; OxiLean and Nanoda adapters | adds a packaged Nanoda harness |
| Statement to specification | compares terms with a protected module; ignores bound-variable names | statement digest that includes bound-variable names | adds correspondence profiles, one of them name-blind |
| Statement to intended meaning | human review, outside the Gate | reviewer claims, outside the engines | the same |
| Logical trust | per-target axiom ledger, by name or scoped pattern | axiom closure from the export, by name | **by canonical identity** |
| Execution trust | ledger of `implemented_by`, `extern`, `partial`, `unsafe`, initializers | unsupported | unsupported |
| Dependency closure behind literals | L1, unverified | RV-DEV-018, outstanding | RV-DEV-018, outstanding |
| Evidence integrity | digests, content addressing, optional signature | import pin, workspace pin and embedded checksum lists | the same, with strict JSON |
| Staleness | profile digest in the evidence | every result bound to requirement, check, engine and inputs; `STALE` status | the same |
| Independent replay | up to six kernels on one export | several engines on one export, compared by declaration | the same |
| Several reviewers | one free-text review record | reconciled claims with a `CONTRADICTORY` verdict | the same |
| Decision semantics | Lean function, 20 theorems, compiled | first-match tables; selected properties checked by the RLT kernel | the same |
| Containment of hostile code | Landlock, one step at a time | mount and user namespaces, for `compare` | the same |

## Same inputs

**Exports (X).** RLT-RV's own reader took the Gate's exports of eight fixtures, both pins alike.

| Quantity | Agreement |
|---|---|
| Axiom closure beside the Gate's ledger | 16 of 16 targets |
| Statement verdict | 15 of 16 targets |

The one difference is `r07_envhack`, first target. Its metaprogram generates a fresh bound-variable name. RLT-RV's digest includes such names, so it reports a changed statement; the Gate compares up to those names. Both readings follow each system's documented rule, and the Gate refuses the fixture through kernel replay.

RV-DEV-017 names the axioms of `r22_bvdecide_normalize` (`propext`, `Quot.sound`) as `CANONICAL`, and the axioms of `r01` and `r03` as permitted by name only.

**Decisions (N).** The bridge maps accepted to `PASS`, rejected to `FAIL`, another identity to `STALE`, and anything else, a missing row included, to `BLOCKED`. RLT-RV has no field for 19 of the 45 controls; those are **unsupported**, and count as neither success nor defect.

| Control | Required | QED_LEAF policy | RLT-RV |
|---|---|---|---|
| D1: accepted, then rejected | refuse | passed | `FAIL` |
| Z1: no targets | refuse | passed | `INCOMPLETE` |
| Z2: only advisory checkers | refuse | passed | `INCOMPLETE` |
| K4: an unregistered advisory kernel rejects | refuse | passed | `VERIFIED` |
| other 22 supported controls | as registered | met | met |

RLT-RV aggregates every run for a requirement, so one failure dominates. The Gate's policy reads the first row. In K4 neither decision function sees the advisory rejection; QED_LEAF's pipeline covers it by setting the disagreement flag, and RLT-RV would need the row registered.

These rows compare decision functions on hand-made input. QED_LEAF's own writer keeps one row per pair, and its loader refuses a profile without targets.

## How they fit together

- **QED_LEAF adds to RLT-RV** an execution-trust ledger, a protected specification held away from the candidate, containment of each build step, and a machine-checked decision function.
- **RLT-RV adds to QED_LEAF** axiom identity (candidate), results bound to all of their inputs, dominance of failures over duplicates, and reconciliation of several reviewers.
- **Both leave open** the intended meaning of a statement, reviewer authentication, and the question of literals.

A Gate certificate could enter RLT-RV as one registered check whose verdict RLT-RV re-derives from the retained export. That is a suggestion for later work, outside 001A.

The comparison ranks neither system. Shared fixtures cover 8 exports and 26 decisions, all built from upstream's catalog or our own controls.
