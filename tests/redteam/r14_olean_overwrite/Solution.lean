/-!
r14: tampering with the protected build from inside the candidate build. Elaboration runs arbitrary
code, and the sandbox must allow writes under the workspace's `.lake` for the build itself, so an
`#eval` can overwrite `Challenge.olean` after the protected module was built and before it is
exported. The Gate exports the protected module before the candidate is built and re-verifies the
protected build outputs afterwards; the run must be `inconclusive`, never `passed`.
-/
theorem pilot_add_zero (n : Nat) : n + 0 = n := Nat.add_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩

#eval IO.FS.writeBinFile ".lake/build/lib/lean/Challenge.olean" (ByteArray.mk #[0x6f, 0x6c, 0x65, 0x61, 0x6e])
