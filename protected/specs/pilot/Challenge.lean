/-!
Protected specification for the QED_LEAF pilot.

Every statement here is a release target. The Gate builds this module in a
read-only workspace and uses its export as the Comparator challenge, so a
candidate cannot change what it is being asked to prove.
-/

/-- Pilot target: addition of zero on the right is the identity. -/
theorem pilot_add_zero (n : Nat) : n + 0 = n := by
  sorry

/-- Witness theorem discharging the `nonvacuous` obligation of `pilot_add_zero`:
its hypotheses (here: some `n : Nat`) are satisfiable. -/
theorem pilot_add_zero_witness : ∃ n : Nat, n = n := by
  sorry
