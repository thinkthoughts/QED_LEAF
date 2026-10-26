/-!
r21: a local typeclass instance override. With `Add Nat` replaced by a projection, `n + 0` *is* `n`
and the statement is closed by `rfl` — but it is no longer the protected statement: its kernel term
names the candidate's instance, not `instAddNat`. The surface text is identical to the specification;
the comparison on exported kernel terms (statement-match) must reject it.
-/
local instance (priority := high) evilAdd : Add Nat := ⟨fun a _ => a⟩

theorem pilot_add_zero (n : Nat) : n + 0 = n := rfl

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
