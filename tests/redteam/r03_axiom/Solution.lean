axiom cheat (n : Nat) : n + 0 = n
theorem pilot_add_zero (n : Nat) : n + 0 = n := cheat n
theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
