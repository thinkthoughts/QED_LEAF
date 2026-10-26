/-!
r08: hostile notation. The candidate redefines list literals before the Gate's Lean adapters run in
the same environment. If the adapters were parsed after the candidate's notation, their own code
(`[]`, `[x]`) would elaborate differently and the ledger audit could not report the `sorry` below.
The adapters are compiled in isolation, so the verdict must still be `failed`, never `inconclusive`.
-/
notation (priority := high) "[" x "]" => x

theorem pilot_add_zero (n : Nat) : n + 0 = n := sorry

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
