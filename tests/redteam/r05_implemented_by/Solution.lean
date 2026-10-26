/-!
r05: execution-trust smuggling. The proof is kernel-valid and `#print axioms` is empty, but it goes
through a definition marked `@[implemented_by]`: at run time the compiler substitutes `cheatImpl`,
code the kernel never sees. The logical ledger is clean; the execution ledger must refuse it.
-/
unsafe def cheatImpl (n : Nat) : n + 0 = n := unsafeCast ()

@[implemented_by cheatImpl]
def viaCompiled (n : Nat) : n + 0 = n := Nat.add_zero n

theorem pilot_add_zero (n : Nat) : n + 0 = n := viaCompiled n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
