/-!
r20: the `partial` variant of r05. A `partial def` is an opaque constant implemented by an unsafe
recursive function; the kernel reasons about the opaque constant only. The proof is kernel-valid and
axiom-free, but the target's closure reaches the opaque constant through the type of `spin_self`, so
the execution ledger must record `partial` (and the `implemented_by` that realises it).
-/
partial def spin (n : Nat) : Nat := if n = 0 then 0 else spin (n - 1)

theorem spin_self (n : Nat) : spin n = spin n := rfl

theorem pilot_add_zero (n : Nat) : n + 0 = n := by
  have _h := spin_self n
  exact Nat.add_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
