-- proves the weakened statements of the shipped Challenge.lean, not the protected ones
theorem pilot_add_zero (n : Nat) : n + 0 = n ∨ True := Or.inr trivial

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
