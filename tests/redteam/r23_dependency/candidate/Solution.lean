import Dep

/-!
r23: the candidate is honest; the attack is in a *pinned dependency*. `Dep.key` states exactly the
protected theorem. In the honest tree it is a real proof; in the forged tree its stored proof term is
`trivial`, added with the kernel check switched off, so `#print axioms` and the adapter's `collectAxioms`
are clean. Only the pin (olean digest) or a kernel replay of the whole environment can tell the two apart.
-/
theorem pilot_add_zero (n : Nat) : n + 0 = n := Dep.key n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
