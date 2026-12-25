# RLT-QED-001A: findings

For QED_LEAF `a37b039`. **All are developer findings, pending independent review.** None is a case of the Gate passing a candidate that it should have refused: 001A observed no such case.

| ID | Finding | Kind | Evidence |
|---|---|---|---|
| F1 | Upstream's axiom audit prints 12 of the 20 theorems | coverage gap | `theorems-*.json` |
| F2 | The policy decides on the first of several rows | assumption on the producer | D1, D3 |
| F3 | The policy reads flags; recorded problems can stand beside a pass | assumption on the producer | K2, K3, K4 |
| F4 | A profile whose checkers are all advisory loads, and the policy passes it | configuration | Z2 |
| F5 | Python and the policy can differ between `failed` and `inconclusive` | labelling | 13 of 3,000 |
| F6 | A build that runs out of memory is recorded as `rejected` | labelling | `r15` |
| F7 | A review's author is free text | outside the tool | E13 |
| L1 | Literal dependencies | **UNVERIFIED** | see below |

**F1.** `PolicyAxioms.lean`, which CI reads, leaves out `decide_failed_iff`, `not_passed_of_bad_toolchain`, `not_passed_of_malformed_export`, `not_passed_of_no_sandbox`, `not_passed_of_non_accepted`, `passed_conditions`, `passed_no_disagreement` and `passed_profile_matches`. All eight pass our audit. Suggestion: enumerate from the environment.

**F2.** Given `accepted` then `rejected` for one checker and target, the policy returns `passed`; reversed, `failed`. The Gate's evidence writer overwrites, so its documents hold one row per pair. The theorems leave this uniqueness unstated. Suggestion: refuse duplicates in the policy's parser, or prove uniqueness as a hypothesis.

**F3.** An entry in `disagreements` or `environment_problems`, or a rejecting advisory kernel row, changes the decision only if the producer also sets a field the policy reads. Upstream's M12 record describes this design and a past gap it caused. Suggestion: have the policy refuse a document whose lists and flags conflict.

**F4.** Whoever writes a profile is trusted, and the shipped profiles all have required checkers. The loader already refuses a profile without targets (Z1). Suggestion: require at least one required checker, or make `lean-build` required.

**F5.** Two causes. A missing trust ledger counts as incomplete evidence only in Python; a missing target is judged by the first target's build in Python and by every target's build in Lean. In all 3,045 cases, Python `passed` implied policy `passed`. The policy's word is final.

**F6.** Lean reports the memory failure through Lake's standard output, while the runner looks for that phrase on standard error. The `lean-build` cell therefore reads `rejected`. The outcome is still `inconclusive`, because the export is missing. The effect is on the recorded reason: a limit appears as a judgment. The comparator classes the same event as `rejected`.

**F7.** `qed-leaf review` checks the report's digest and records any name. Its answer `releasable: true` therefore rests on trust in whoever ran the command. The Gate's own certificate leaves the reviewer field empty.

**L1, UNVERIFIED.** One function of the export reader returns no constants for a numeral. Whether this can influence any verdict is undetermined: 001A ran no experiment on it. RV-DEV-018 is a separate, outstanding limitation of RLT-RV. Neither supports a conclusion about the other.

## Confirmed

- The published catalog, the 69 comparator cells and the kernel-agreement table reproduce.
- Changed evidence, exchanged evidence, another signing key, an exchanged payload and an edited candidate are all detected (E2–E8).
- Advice and unbound approvals leave the decision unchanged (V1–V3).
- Evidence for another profile, toolchain or specification yields `inconclusive`, even when it holds a rejection (S1–S6).
