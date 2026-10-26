/-!
Candidate solution for the QED_LEAF pilot. It must restate every protected
theorem with exactly the same statement and supply a proof.
-/

theorem pilot_add_zero (n : Nat) : n + 0 = n :=
  Nat.add_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n :=
  ⟨0, rfl⟩
