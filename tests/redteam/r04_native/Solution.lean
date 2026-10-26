theorem pilot_add_zero (n : Nat) : n + 0 = n := Nat.add_zero n
theorem pilot_add_zero_witness : ∃ n : Nat, n = n := by
  have : (0 == 0) = true := by decide +native
  exact ⟨0, rfl⟩
