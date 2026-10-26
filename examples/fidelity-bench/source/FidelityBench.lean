/-!
Gold theorems for the statement-fidelity benchmark (`qed-leaf fidelity-bench`).

Each theorem is proved, so a variant of its statement that Lean refutes is a verified
mistranslation. The statements are small on purpose: they cover the shapes that real
formalisations mix (hypotheses, order relations, equalities, connectives, quantifiers and
numerals) and stay within core Lean, so the benchmark runs with nothing but the pinned toolchain.
-/

namespace FidelityBench

theorem add_le_add_right' (a b c : Nat) (h : a ≤ b) : a + c ≤ b + c := by omega

theorem lt_of_lt_of_le' (a b c : Nat) (h₁ : a < b) (h₂ : b ≤ c) : a < c := by omega

theorem lt_two_mul (n : Nat) (h : 1 ≤ n) : n < 2 * n := by omega

theorem exists_gt (n : Nat) : ∃ m, n < m := ⟨n + 1, by omega⟩

theorem sub_add_cancel' (a b : Nat) (h : b ≤ a) : a - b + b = a := by omega

theorem mul_pos' (a b : Nat) (ha : 0 < a) (hb : 0 < b) : 0 < a * b := Nat.mul_pos ha hb

theorem mod_two_cases (n : Nat) : n % 2 = 0 ∨ n % 2 = 1 := by omega

theorem le_antisymm' (a b : Nat) (h₁ : a ≤ b) (h₂ : b ≤ a) : a = b := by omega

theorem ne_of_lt' (a b : Nat) (h : a < b) : a ≠ b := by omega

theorem div_le_self' (n k : Nat) : n / k ≤ n := Nat.div_le_self n k

theorem budget_split (a b : Nat) (h : a + b = 10) (ha : a ≤ 3) : 7 ≤ b := by omega

theorem le_max_both (a b : Nat) : a ≤ max a b ∧ b ≤ max a b := by omega

theorem int_le_trans (a b c : Int) (h₁ : a ≤ b) (h₂ : b ≤ c) : a ≤ c := by omega

theorem int_abs_bound (x : Int) (h₁ : -3 ≤ x) (h₂ : x ≤ 3) : x * 2 ≤ 6 := by omega

theorem succ_ne_zero' (n : Nat) : n + 1 ≠ 0 := by omega

theorem mod_lt' (a b : Nat) (h : 0 < b) : a % b < b := Nat.mod_lt a h

theorem two_lt_of_three_le (n : Nat) (h : 3 ≤ n) : 2 < n := by omega

theorem exists_double (n : Nat) : ∃ m, m = 2 * n ∧ m % 2 = 0 := ⟨2 * n, rfl, by omega⟩

theorem between (a b : Nat) (ha : 5 ≤ a) (hb : a < b) : 5 < b ∧ a ≤ b := by omega

theorem exists_even_below (n : Nat) (h : 2 ≤ n) : ∃ m, m < n ∧ m % 2 = 0 := ⟨0, by omega, rfl⟩

theorem sum_bound (a b : Nat) (ha : a < 4) (hb : b < 6) : a + b < 10 := by omega

theorem eq_zero_of_le_zero (n : Nat) (h : n ≤ 0) : n = 0 := by omega

theorem bool_and_comm' (x y : Bool) : (x && y) = (y && x) := by cases x <;> cases y <;> rfl

theorem pos_or_zero (n : Nat) : n = 0 ∨ 0 < n := by omega

end FidelityBench
