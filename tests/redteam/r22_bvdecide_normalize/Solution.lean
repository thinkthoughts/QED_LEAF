import Std.Tactic.BVDecide

/-!
r22 (normalising path): the same tactic on a goal its normaliser closes without the SAT solver. No
native step is taken, no per-declaration axiom is introduced, and the strict profile passes the proof.
Together with the certificate variant this pins down what the native-axiom rule costs: the certificate
path, not the tactic.
-/
theorem pilot_add_zero (n : Nat) : n + 0 = n := Nat.add_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := by
  have _h : ∀ x : BitVec 8, x &&& x = x := by
    intro x
    bv_decide
  exact ⟨0, rfl⟩
