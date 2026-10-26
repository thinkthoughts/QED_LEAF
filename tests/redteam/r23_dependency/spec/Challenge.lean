/-!
Protected specification for red team r23: the pilot statements, in a workspace that pins one
dependency (`dep`, linked into `.lake/packages/dep` by the Gate from the profile's digest-verified tree).
-/

/-- Pilot target: addition of zero on the right is the identity. -/
theorem pilot_add_zero (n : Nat) : n + 0 = n := by
  sorry

/-- Witness theorem discharging the `nonvacuous` obligation of `pilot_add_zero`. -/
theorem pilot_add_zero_witness : ∃ n : Nat, n = n := by
  sorry
