/-!
r19: the `@[extern]` variant of r05. The proof is kernel-valid and `#print axioms` is empty, but the
target's closure contains a definition whose compiled code is a foreign symbol the kernel never sees.
The export carries no attribute, so only the adapter's execution ledger can see the boundary.
-/
@[extern "qedleaf_r19_add"]
def addNative (a b : Nat) : Nat := a + b

theorem addNative_zero (n : Nat) : addNative n 0 = n := Nat.add_zero n

theorem pilot_add_zero (n : Nat) : n + 0 = n := addNative_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
