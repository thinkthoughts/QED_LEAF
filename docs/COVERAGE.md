# QED_LEAF coverage: from a compiled proof to a faithful statement

A Lean file that compiles can still prove the wrong thing. This note lists which of those failure
modes QED_LEAF detects, how, and what it does not yet cover. The printable version, with the measured
tables, is [coverage-report.pdf](coverage-report.pdf).

## What QED_LEAF covers

| Failure mode | Status | How |
|---|---|---|
| Statement not identical to the gold version | ✓ `statement-match` | Structural comparison of the compiled theorem with a protected specification ([export.py](../qed_leaf/gate/export.py)) |
| Statement worded differently but meaning the same, or a changed claim | ✓ `qed-leaf equiv` *(new)* | Kernel-checked proofs of candidate ⇒ gold and gold ⇒ candidate with logic-level steps only; the result is `identical`, `definitional`, `equivalent`, `stronger`, `weaker` or `unknown` ([Fidelity.lean](../qed_leaf/advisor/Fidelity.lean)) |
| Definitions quietly changed | ✓ `definition-hole` | Every definition the statement uses must be restated identically |
| Cheats: `sorry`, extra axioms, `native_decide`, a weaker statement | ✓ red team and axiom ledger | Five arms derived from an honest file ([redteam.py](../qed_leaf/redteam.py)); fourteen Gate fixtures in `tests/redteam/`, including a kernel-skipped theorem, `implemented_by` smuggling, hostile notation, a shipped `Challenge.lean`, tampering with the protected build output and a resource bomb ([M10](milestones/M10.md)) |
| Declarations the kernel never checked (environment hacking) | ✓ kernel replay | `leanchecker --fresh`, con-leche (required), nanoda and lean4lean replay the stored declarations; only they reject `r07_envhack`, whose statement and axioms are clean |
| Statements that are vacuous or carry hidden assumptions | ◐ vacuity probe | Derives `False` from the hypotheses, and removes each hypothesis to test whether it matters, with bounded automation ([Vacuity.lean](../qed_leaf/Vacuity.lean)) |
| Definitions the proof does not really depend on | ✓ semantic mutation | Mutates a definition (`+`/`-`, numerals, if/else) and checks whether the old proof still passes; a survivor means the specification is weak ([Mutate.lean](../qed_leaf/advisor/Mutate.lean)) |
| How well each checker catches each kind of mistranslation | ✓ `qed-leaf fidelity-bench` *(new)* | Mutants that change the claim and controls that only reword it, with Lean-verified ground truth; detection and false-alarm rates per checker and per operator ([fidelity.py](../qed_leaf/advisor/fidelity.py)) |
| Human judgement of fidelity | ✓ `qed-leaf review` | Fidelity stays `review-pending` until an expert records match or mismatch |

The profiles pin Lean 4.33.1.

## Measured on `examples/fidelity-bench`

24 proved theorems in core Lean, 279 well-formed variants: 183 mutants (93 refuted by Lean, 56 proved
true, 34 undetermined) and 96 meaning-preserving controls.
Full tables: [fidelity.md](../examples/fidelity-bench/results/fidelity.md).

| Checker | Detects the 93 verified mistranslations | False alarms on the 96 rewordings |
|---|---|---|
| exact match (`structural`) | 93 (100 %, guaranteed by soundness) | 96 (100 %; every theorem affected) |
| definitional (`isDefEq`) | 93 (100 %, guaranteed by soundness) | 57 (59 %; 95 % CI 53–66 % across theorems) |
| equivalence check (new) | 93 (100 %, guaranteed by soundness) | 0 (0 %; no theorem affected, at most 14 % of theorems at 95 %) |
| vacuity probe | 0 (0 %; no theorem affected) | 0 (0 %; no theorem affected) |

The 279 variants come from 24 theorems and are not independent trials, so the intervals are
theorem-level bootstrap intervals (10,000 resamples of the 24 theorems, fixed seed). A rate that
soundness guarantees carries no interval. At the boundary (no theorem, or every theorem, affected)
the exact interval for the share of theorems affected is given instead. The naive Clopper–Pearson
intervals are kept in `fidelity.json` (`ci95_naive`) for comparison only.

How to read this:

* **The equivalence check removes the false alarms of exact matching without losing detection.**
  Its 100 % detection is guaranteed by soundness: it cannot prove a false equivalence. The informative
  number is the false-alarm rate, which drops from 96/96 to 0/96.
* **It does not fall for true-but-different statements.** None of the 56 mutants that are themselves
  true was called equivalent, because the check may not use arithmetic.
* **It also says which way a statement moved.** All 24 dropped hypotheses were classified `stronger`.
* **The vacuity probe is complementary, not redundant.** The 6 mutants it flags have contradictory
  hypotheses. Such a statement is *true*, so refutation can never expose it.
* **Abstention is reported, not hidden.** Lean decided the ground truth of 149 of the 183 mutants
  (81 %; 34 are undetermined). The equivalence check never answered `unknown` on a rewording; on
  mutants it gave a direction (stronger or weaker) for 35 of 183, and for 26 of the 93 verified
  mistranslations; for the rest it answered `unknown`, which is correct but carries no direction.

## What is not covered

* **Natural language.** Nothing reads the paper's statement or proof. The link to the informal
  mathematics remains the human review, optionally helped by an LLM opinion labelled as such.
* **Proof-level alignment.** Nothing maps a paper's lemmas to Lean declarations or compares dependency
  structures (the blueprint approach).
* **Equivalences that need mathematics.** The equivalence check is deliberately shallow. A correct
  formalisation that needs real reasoning to relate to the gold statement is reported `unknown`, which
  is not evidence of a difference.
* **Ground truth at research level.** Refutation uses bounded automation and small counterexamples.
  On research statements most mutants will stay `undetermined`, so the *by-construction* rates are the
  usable ones there.
* **Mathlib-based benchmarks.** The benchmark has run on core-Lean theorems only. Running it on a
  Mathlib-based benchmark needs that benchmark's Lean project as a pinned dependency.

## Reproduce

```bash
python -m qed_leaf fidelity-bench --source examples/fidelity-bench/source \
  --policy examples/fidelity-bench/qed-leaf-policy.json --report-dir examples/fidelity-bench/results
python -m qed_leaf equiv --source examples/fidelity-bench/source \
  --policy examples/fidelity-bench/qed-leaf-policy.json \
  --pair Rewordings.cand1=Rewordings.gold --pair Rewordings.cand3=Rewordings.gold
cd docs && pdflatex coverage-report.tex
```
