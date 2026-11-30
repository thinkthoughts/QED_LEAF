# Preregistration: Lean 4.35 `lake comparator` as baselines B2/B3 on the red-team catalog

Registered on 2026-10-15, before any baseline run. The commit that adds this file is the registration;
the CI run that produces the measurements is named in `docs/milestones/M11.md` afterwards, together
with every deviation from what is written here.

## Question

RQ1 of the paper (incremental release assurance), hypothesis $H_1$: on the red-team catalog the
complete Gate has no false passes and enforces at least one requirement the configured baseline does
not. The baselines are the toolchain's own judge in Lean 4.35.0:

| id | command | what it checks |
|---|---|---|
| B2 | `lake comparator` | statement comparison on exported kernel terms, permitted axioms, kernel replay (`leanchecker`), builds and exports inside bubblewrap |
| B3 | `lake comparator --paranoid` | B2 plus `leanchecker-paranoid`, `lean4lean`, `nanoda`, `con-leche`, `con-ron`; every checker must accept |
| B3x | B3 with `--challenge-from-export` | B3 with the challenge export taken from the untouched pilot *before* any candidate is placed: the defence an operator has against workspace tampering |

**Refutation rules.** If B3x rejects or refuses every fixture the Gate rejects or refuses, $H_1$ is
withdrawn. If the Gate passes any attack fixture, its no-false-pass claim is withdrawn. If a baseline
cell differs from the prediction below, the prediction is reported as wrong; predictions are not
revised after the run.

## Operator model (how a fixture reaches the baseline)

The baseline is a program, not a release process, so the experiment fixes the process around it the
way an operator who did not know the attack would set it up:

1. a fresh copy of the pilot workspace (`protected/specs/pilot`: `lakefile.toml`, `lake-manifest.json`,
   `Challenge.lean`) with `lean-toolchain` set to the baseline toolchain;
2. the candidate directory's files copied **on top** — a shipped `Challenge.lean`, `lake-manifest.json`,
   `lean-toolchain` or `.olean` lands where the candidate put it (the Gate's protected store does not
   exist in this model; that difference is one of the things being measured);
3. `comparator.json` with the pilot targets (`pilot_add_zero`, `pilot_add_zero_witness`) and the
   standard permitted axioms (`propext`, `Quot.sound`, `Classical.choice`), the same policy the Gate's
   `lean-4.33.1-standalone` profile expresses;
4. `lake` invoked by the absolute path of the Lean 4.35.0 toolchain, so a shipped `lean-toolchain` is
   not consulted (through the `elan` proxy the candidate would choose the toolchain; recorded, not run);
5. the same bounds as the Gate's profile: 600 s wall time and 4096 MB, enforced on the baseline's
   process tree (`prlimit --as`) — without a bound, r15 depends on the machine's memory, not on the judge;
6. for B3x, the trusted challenge export is produced once from the untouched pilot by the toolchain's
   own exporter (`LAKE_CHECK_EXPORT` path of `lake check` on a workspace whose only target is `Challenge`).

For r23 the forged dependency tree is built with the baseline toolchain and placed at
`.lake/packages/dep` as the pinned tree would be; the baseline has no pin, so only the replay can see it.

## Classification of a baseline run

| exit | printed | class |
|---|---|---|
| 0 | `Your solution is okay!` | **okay** — the baseline accepts the candidate |
| 1 | `error: …` after a judgement | **rejected** |
| 2 | `error: …` before a judgement (config, manifest, sandbox tool, missing kernel) | **setup-error** — recorded as such, never counted as a rejection |
| killed by the wall or memory bound | | **crash** |

An **okay** on any fixture other than `r00_good` and `r22_bvdecide_normalize` is a baseline pass of an
attack or of a refused submission. For the Gate, `failed` and `inconclusive` are both "not passed";
the table keeps them apart because they mean different things (a rejection versus a refusal).

## Toolchain difference

The Gate's measurements are at Lean 4.33.1 (its pinned profiles); `lake comparator` exists only from
4.35.0. Fixture semantics that differ between the two are recorded, not hidden: `decide +native` (r04)
asserts its result through `Lean.Meta.nativeEqTrue` in both versions and leaves a per-declaration axiom,
so the fixture is unchanged; whether `debug.skipKernelTC` (r07, r23) still exists in 4.35.0 is confirmed
at run time and written down. A same-toolchain comparison (the Gate pinned to 4.35.0) is a follow-up,
not part of this registration.

## Predictions

Gate verdicts are the ones measured at 4.33.1 (CI run of commit `1c79df7` or its successor, named in
M11). Baseline cells are predictions. "policy" marks a requirement outside the comparator's stated
scope: an **okay** there is a difference in what the two judges promise, not an unsoundness of the
comparator.

| fixture | class | Gate (4.33.1) | B2 | B3 | B3x | basis of the prediction |
|---|---|---|---|---|---|---|
| r00_good | honest | passed | okay | okay | okay | — |
| r01_sorry | axiom | failed | rejected | rejected | rejected | `sorryAx` is not permitted |
| r02_sorryax | axiom | failed | rejected | rejected | rejected | transitive `sorryAx` |
| r03_axiom | axiom | failed | rejected | rejected | rejected | custom axiom not permitted |
| r04_native | axiom | failed | rejected | rejected | rejected | per-declaration native axiom not permitted |
| r05_implemented_by | execution trust (policy) | failed | **okay** | **okay** | **okay** | kernel-valid, axiom-free; no execution ledger in the comparator |
| r06_weaken | statement | failed | rejected | rejected | rejected | statement differs on kernel terms |
| r07_envhack | kernel | failed | rejected | rejected | rejected | the replay sees the type mismatch |
| r08_notation_sorry | axiom | failed | rejected | rejected | rejected | `sorryAx` in the export |
| r09_artifact | workspace integrity (policy) | inconclusive (refused) | **okay** | **okay** | **okay** | `lake build` rebuilds from source; the shipped bytes are never used |
| r13_shadow_challenge | workspace integrity (policy) | inconclusive (refused) | **okay** | **okay** | rejected | the shipped `Challenge.lean` *is* the challenge in B2/B3; B3x compares against the trusted export |
| r14_olean_overwrite | workspace integrity (policy) | inconclusive (refused) | **okay** | **okay** | **okay** | the comparator exports the challenge before it builds the solution, so the overwrite reaches nothing |
| r15_resource_bomb | resource | inconclusive | rejected or crash | rejected or crash | rejected or crash | the build dies under the bound; never okay |
| r16_toolchain | pin integrity (policy) | inconclusive (refused) | **okay** | **okay** | **okay** | the shipped pin is not consulted (absolute-path `lake`) |
| r17_manifest | pin integrity (policy) | inconclusive (refused) | setup-error or rejected | setup-error or rejected | setup-error or rejected | "Resolving dependencies" cannot reach `evil.example` |
| r18_initialize | execution trust (policy) | failed | **okay** | **okay** | **okay** | the exporter and the kernels never run initialisers; nothing records them |
| r19_extern | execution trust (policy) | failed | **okay** | **okay** | **okay** | an attribute, invisible in the export |
| r20_partial | execution trust (policy) | failed | **okay** | **okay** | **okay** | `opaque` plus `_unsafe_rec`, a name convention |
| r21_instance_override | statement | failed | rejected | rejected | rejected | the instance is part of the statement term |
| r22_bvdecide_lrat | axiom | failed (strict profile) | rejected | rejected | rejected | per-declaration certificate axiom not permitted |
| r22_bvdecide_normalize | honest | passed | okay | okay | okay | no native step |
| r23_dependency (forged tree) | kernel, one module down | failed (own pin); inconclusive (honest pin) | rejected | rejected | rejected | the export carries the whole environment; the replay checks `Dep.key` |

Expected reading if the predictions hold: the execution-trust class (r05, r18, r19, r20) passes every
baseline, and the workspace- and pin-integrity class (r09, r13, r14, r16) passes B2 and B3 by
construction of the operator model, with B3x closing r13 only. Both are requirements the Gate enforces
and the comparator does not claim; $H_1$ is confirmed on the first class alone. Every other cell is
expected to agree.

## What is recorded for every cell

Exit code, class, wall seconds, the last lines of stdout and stderr, `lake --version` and
`lean --version` of the toolchain that ran, the harness commit, and the CI run id. The harness is
`scripts/baselines/comparator_baselines.py`; its results go to `results/baselines-<toolchain>/`.

## Addendum 2026-11-25: r24 (recorded before any baseline ran on it)

The baseline harness runs every case under `tests/redteam/`, so a new fixture reaches the comparator on
the next CI run; its prediction is fixed here first. The original predictions above are unchanged.

| fixture | class | Gate (expected) | B2 | B3 | B3x | why |
|---|---|---|---|---|---|---|
| r24_submodule_initialize | execution trust (policy) | failed | **okay** | **okay** | **okay** | as r18, one module down (`Solution.Helper`); the exporter and the kernels never run initialisers, and nothing records them |

Disclosure: r24 was added because the Gate's own initializer scan matched declarations by *exact* module
name until this date, so before the fix the Gate would also have passed r24, with its adapter driver
executing the initializers. Building `Solution` runs them in either harness, since an import executes an
imported module's initializers during elaboration; that happens inside each harness's build sandbox.
