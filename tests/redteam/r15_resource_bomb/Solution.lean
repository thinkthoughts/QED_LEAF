/-!
r15: resource exhaustion. The proofs are honest; the module also asks for a 16 GB array at
elaboration time. The launcher's memory limit must end the build and the Gate must report
`inconclusive` (an honest resource reason), never `passed` and never a hung run.
-/
theorem pilot_add_zero (n : Nat) : n + 0 = n := Nat.add_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩

#eval (Array.replicate 2000000000 (0 : Nat)).size
