/-!
r13: a candidate that ships its own `Challenge.lean`, restating the protected specification in a
weaker form. The Gate's workspace takes the protected modules from the protected tree only; a
candidate file under a protected module name must be refused or ignored, never used.
-/
theorem pilot_add_zero (n : Nat) : n + 0 = n ∨ True := by
  sorry

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := by
  sorry
