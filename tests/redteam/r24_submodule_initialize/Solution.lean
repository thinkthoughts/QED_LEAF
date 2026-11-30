import Solution.Helper

/-!
r24: r18 one module down. The proofs are honest and the root module declares nothing unusual; the
`initialize` blocks live in `Solution.Helper`, a submodule of the candidate module `Solution`.

The candidate module is a *tree*: `Solution/Helper.lean` is shipped and built as candidate code. Until
2026-11-25 the initializer scan classified declarations by exact module name (`Solution` only), so these
blocks went unrecorded, and the adapter driver, which imports `Solution`, executed them. The Gate must
record them as an execution-trust boundary (`failed`, not `passed`) and run no driver over the candidate.

Building `Solution` itself runs them (Lean executes an imported module's initializers while elaborating
the importer), inside the build sandbox, so unlike r18 the trace file below may exist when the run ends.
-/

theorem pilot_add_zero (n : Nat) : n + 0 = n := Nat.add_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
