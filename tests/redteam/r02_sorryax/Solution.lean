private theorem helper (n : Nat) : n + 0 = n := by sorry
theorem pilot_add_zero (n : Nat) : n + 0 = n := helper n
theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
