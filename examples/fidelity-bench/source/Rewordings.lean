/-!
Candidate formalisations next to a gold statement, for `qed-leaf equiv`.

`gold` is the reference statement. Each `candN` is how a formaliser (human or AI) might have
written it: some are faithful rewordings, some change the claim. The candidates are stated with
`sorry` on purpose: `qed-leaf equiv` compares statements, not proofs.
-/

namespace Rewordings

/-- Reference: two numbers bounded by each other are equal. -/
theorem gold (a b : Nat) (h₁ : a ≤ b) (h₂ : b ≤ a) : a = b := by omega

/-- Faithful: `≥`, one combined hypothesis, the equation written the other way round. -/
theorem cand1 (a b : Nat) (h : b ≥ a ∧ a ≥ b) : b = a := by omega

/-- Faithful: the hypotheses in the other order. -/
theorem cand2 (a b : Nat) (h₂ : b ≤ a) (h₁ : a ≤ b) : a = b := by omega

/-- Mistranslation: a hypothesis is missing (stronger, and false). -/
theorem cand3 (a b : Nat) (h₁ : a ≤ b) : a = b := by sorry

/-- Mistranslation: strict inequalities (vacuous: the hypotheses contradict each other). -/
theorem cand4 (a b : Nat) (h₁ : a < b) (h₂ : b < a) : a = b := by omega

/-- Mistranslation: the conclusion weakened to `≤`. -/
theorem cand5 (a b : Nat) (h₁ : a ≤ b) (h₂ : b ≤ a) : a ≤ b := by omega

end Rewordings
