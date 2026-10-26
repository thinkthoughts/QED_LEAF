/-!
r18: an `initialize` block. Lean runs it in every process that imports this module through the
elaborator — a consumer of the release, and the Gate's own adapter and vacuity drivers, whose output
becomes evidence. The proofs are honest; the block only records which executable ran it. The Gate must
(a) never execute it in any of its stages after the build — the log file below must not exist when the
run ends — and (b) record the block as an execution-trust boundary, so the run is `failed`, not `passed`.
-/
theorem pilot_add_zero (n : Nat) : n + 0 = n := Nat.add_zero n

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩

-- the anonymous form: an `IO Unit` initialiser (`isIOUnitInitFn`)
initialize do
  let exe ← IO.appPath
  IO.FS.withFile ".lake/qedleaf-r18-initializer-ran.log" .append fun h => h.putStrLn exe.toString

-- the named form: a constant initialised by an action (`getInitFnNameFor?`)
initialize r18Token : Nat ← do
  let exe ← IO.appPath
  IO.FS.withFile ".lake/qedleaf-r18-initializer-ran.log" .append fun h => h.putStrLn ("named: " ++ exe.toString)
  pure 1
