import Std.Tactic.BVDecide

/-!
r22 (certificate path): a legitimate proof whose `bv_decide` call needs the SAT solver. The LRAT
certificate is checked by native code and the tactic records that step as a per-declaration axiom
(`pilot_add_zero_witness._native.bv_decide.ax_…` in Lean 4.33.1). Under the strict profile this is a
non-permitted axiom (the same cell as r04); a profile that declares trust in the compiler and the LRAT
checker admits it through a *target-scoped* pattern and records the declared trust.
-/
theorem pilot_add_zero (n : Nat) : n + 0 = n := Nat.add_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := by
  have _h : ∀ x y : BitVec 8, x * y = y * x := by
    intro x y
    bv_decide
  exact ⟨0, rfl⟩
