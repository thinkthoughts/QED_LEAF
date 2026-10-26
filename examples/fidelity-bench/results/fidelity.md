# Statement-fidelity benchmark

24 gold theorems, 279 well-formed variants (183 mutants, 96 controls; 0 ill-typed variants discarded).
Mutants refuted by Lean (verified mistranslations): 93; proved true: 56; undetermined: 34.

## Checkers

| Checker | Detects verified mistranslations | Detects all mutants | False alarms on rewordings |
|---|---|---|---|
| structural | 93/93 (100.0%, guaranteed by soundness) | 183/183 (100.0%; 24/24 theorems affected, 95% CI 85.8–100.0% of theorems) | 96/96 (100.0%; 24/24 theorems affected, 95% CI 85.8–100.0% of theorems) |
| definitional | 93/93 (100.0%, guaranteed by soundness) | 183/183 (100.0%; 24/24 theorems affected, 95% CI 85.8–100.0% of theorems) | 57/96 (59.4%, 95% CI 52.8–66.3 across theorems) |
| equivalence | 93/93 (100.0%, guaranteed by soundness) | 183/183 (100.0%; 24/24 theorems affected, 95% CI 85.8–100.0% of theorems) | 0/96 (0.0%; 0/24 theorems affected, 95% CI 0.0–14.2% of theorems) |
| vacuity | 0/93 (0.0%; 0/24 theorems affected, 95% CI 0.0–14.2% of theorems) | 6/183 (3.3%, 95% CI 0.5–6.8 across theorems) | 0/96 (0.0%; 0/24 theorems affected, 95% CI 0.0–14.2% of theorems) |

Uncertainty: variants of one theorem are not independent trials: ci95 is a theorem-level bootstrap (10000 resamples, seed 20261013); rates that soundness guarantees carry no interval; at the boundary (no theorem, or every theorem, with an event) theorems.ci95 gives the exact interval for the share of theorems affected; ci95_naive (Clopper-Pearson over variants) is kept for comparison only.

## Abstention and coverage

| Question | Answer |
|---|---|
| Ground truth decided (mutant refuted or proved by Lean) | 149/183 (81.4%, 95% CI 72.0–88.7 across theorems) |
| Mutants by ground truth | refuted 93, proved 56, undetermined 34 |
| Equivalence check answers `unknown` on a rewording | 0/96 (0.0%; 0/24 theorems affected, 95% CI 0.0–14.2% of theorems) |
| Equivalence check gives a direction (stronger / weaker) on a mutant | 35/183 (19.1%, 95% CI 12.9–26.2 across theorems) |
| Equivalence check gives a direction on a verified mistranslation | 26/93 (28.0%, 95% CI 20.0–36.8 across theorems) |
| Relations reported on rewordings | equivalent 96 |
| Relations reported on mutants | unknown 148, stronger 31, weaker 4 |
| Vacuity probe on rewordings | consistent 96 |
| Vacuity probe on mutants | consistent 177, contradictory 6 |

abstention is an answer of its own: the refutation automation leaves a mutant undetermined, the equivalence check answers unknown (no direction), the vacuity probe cannot decide.

## Per theorem

| Theorem | Controls | Mutants | Refuted | False alarms: structural / definitional / equivalence / vacuity | Verified detections: structural / definitional / equivalence / vacuity |
|---|---|---|---|---|---|
| FidelityBench.add_le_add_right' | 3 | 6 | 4 | 3 / 1 / 0 / 0 | 4 / 4 / 4 / 0 |
| FidelityBench.between | 8 | 14 | 7 | 8 / 4 / 0 / 0 | 7 / 7 / 7 / 0 |
| FidelityBench.bool_and_comm' | 2 | 2 | 1 | 2 / 2 / 0 / 0 | 1 / 1 / 1 / 0 |
| FidelityBench.budget_split | 6 | 12 | 6 | 6 / 4 / 0 / 0 | 6 / 6 / 6 / 0 |
| FidelityBench.div_le_self' | 2 | 3 | 2 | 2 / 1 / 0 / 0 | 2 / 2 / 2 / 0 |
| FidelityBench.eq_zero_of_le_zero | 3 | 6 | 4 | 3 / 2 / 0 / 0 | 4 / 4 / 4 / 0 |
| FidelityBench.exists_double | 4 | 8 | 3 | 4 / 4 / 0 / 0 | 3 / 3 / 3 / 0 |
| FidelityBench.exists_even_below | 5 | 12 | 3 | 5 / 3 / 0 / 0 | 3 / 3 / 3 / 0 |
| FidelityBench.exists_gt | 2 | 4 | 1 | 2 / 1 / 0 / 0 | 1 / 1 / 1 / 0 |
| FidelityBench.int_abs_bound | 5 | 11 | 3 | 5 / 3 / 0 / 0 | 3 / 3 / 3 / 0 |
| FidelityBench.int_le_trans | 5 | 7 | 4 | 5 / 3 / 0 / 0 | 4 / 4 / 4 / 0 |
| FidelityBench.le_antisymm' | 6 | 8 | 5 | 6 / 4 / 0 / 0 | 5 / 5 / 5 / 0 |
| FidelityBench.le_max_both | 4 | 6 | 4 | 4 / 2 / 0 / 0 | 4 / 4 / 4 / 0 |
| FidelityBench.lt_of_lt_of_le' | 6 | 9 | 6 | 6 / 3 / 0 / 0 | 6 / 6 / 6 / 0 |
| FidelityBench.lt_two_mul | 3 | 10 | 5 | 3 / 1 / 0 / 0 | 5 / 5 / 5 / 0 |
| FidelityBench.mod_lt' | 3 | 7 | 3 | 3 / 1 / 0 / 0 | 3 / 3 / 3 / 0 |
| FidelityBench.mod_two_cases | 4 | 8 | 6 | 4 / 4 / 0 / 0 | 6 / 6 / 6 / 0 |
| FidelityBench.mul_pos' | 5 | 8 | 4 | 5 / 3 / 0 / 0 | 4 / 4 / 4 / 0 |
| FidelityBench.ne_of_lt' | 3 | 5 | 3 | 3 / 1 / 0 / 0 | 3 / 3 / 3 / 0 |
| FidelityBench.pos_or_zero | 4 | 6 | 4 | 4 / 3 / 0 / 0 | 4 / 4 / 4 / 0 |
| FidelityBench.sub_add_cancel' | 3 | 5 | 3 | 3 / 2 / 0 / 0 | 3 / 3 / 3 / 0 |
| FidelityBench.succ_ne_zero' | 2 | 5 | 3 | 2 / 1 / 0 / 0 | 3 / 3 / 3 / 0 |
| FidelityBench.sum_bound | 5 | 11 | 4 | 5 / 3 / 0 / 0 | 4 / 4 / 4 / 0 |
| FidelityBench.two_lt_of_three_le | 3 | 10 | 5 | 3 / 1 / 0 / 0 | 5 / 5 / 5 / 0 |

## Operators

| Operator | Kind | n | Refuted / proved / undetermined | Alarms: structural / definitional / equivalence / vacuity | Equivalence relation (eq / stronger / weaker / unknown) |
|---|---|---|---|---|---|
| < sides swapped | mutant | 16 | 10 / 4 / 2 | 16 / 16 / 16 / 3 | 0 / 0 / 0 / 16 |
| < → ≤ | mutant | 16 | 6 / 7 / 3 | 16 / 16 / 16 / 0 | 0 / 1 / 0 / 15 |
| = → ≠ | mutant | 11 | 9 / 0 / 2 | 11 / 11 / 11 / 0 | 0 / 0 / 0 / 11 |
| hypothesis dropped | mutant | 24 | 23 / 1 / 0 | 24 / 24 / 24 / 0 | 0 / 24 / 0 / 0 |
| numeral +1 | mutant | 23 | 8 / 9 / 6 | 23 / 23 / 23 / 0 | 0 / 3 / 1 / 19 |
| numeral −1 | mutant | 16 | 5 / 8 / 3 | 16 / 16 / 16 / 0 | 0 / 1 / 3 / 12 |
| ∀ → ∃ | mutant | 24 | 0 / 8 / 16 | 24 / 24 / 24 / 0 | 0 / 0 / 0 / 24 |
| ∃ → ∀ | mutant | 3 | 3 / 0 / 0 | 3 / 3 / 3 / 0 | 0 / 0 / 0 / 3 |
| ∧ → ∨ | mutant | 4 | 0 / 3 / 1 | 4 / 4 / 4 / 0 | 0 / 0 / 0 / 4 |
| ∨ → ∧ | mutant | 2 | 2 / 0 / 0 | 2 / 2 / 2 / 0 | 0 / 0 / 0 / 2 |
| ≠ → = | mutant | 2 | 2 / 0 / 0 | 2 / 2 / 2 / 0 | 0 / 0 / 0 / 2 |
| ≤ sides swapped | mutant | 21 | 20 / 1 / 0 | 21 / 21 / 21 / 0 | 0 / 2 / 0 / 19 |
| ≤ → < | mutant | 21 | 5 / 15 / 1 | 21 / 21 / 21 / 3 | 0 / 0 / 0 / 21 |
| < written as > | control | 16 | equivalent by construction | 16 / 0 / 0 / 0 | 16 / 0 / 0 / 0 |
| = sides swapped | control | 11 | equivalent by construction | 11 / 11 / 0 / 0 | 11 / 0 / 0 / 0 |
| double negation | control | 24 | equivalent by construction | 24 / 24 / 0 / 0 | 24 / 0 / 0 / 0 |
| hypotheses curried | control | 8 | equivalent by construction | 8 / 8 / 0 / 0 | 8 / 0 / 0 / 0 |
| hypotheses reordered | control | 8 | equivalent by construction | 8 / 8 / 0 / 0 | 8 / 0 / 0 / 0 |
| ∧ commuted | control | 4 | equivalent by construction | 4 / 4 / 0 / 0 | 4 / 0 / 0 / 0 |
| ∨ commuted | control | 2 | equivalent by construction | 2 / 2 / 0 / 0 | 2 / 0 / 0 / 0 |
| ≠ written as ¬ = | control | 2 | equivalent by construction | 2 / 0 / 0 / 0 | 2 / 0 / 0 / 0 |
| ≤ written as ≥ | control | 21 | equivalent by construction | 21 / 0 / 0 / 0 | 21 / 0 / 0 / 0 |

Ground truth: controls are equivalent by construction; a mutant is a verified mistranslation when Lean refutes it (kernel-checked negation or a decide-checked counterexample), which is sound because the gold statement is a theorem; every mutant changes the claim by construction.
