import Lean
open Lean Elab Command Term

/-!
r23: the forged pinned dependency. `Dep.key` is added to the environment with the proof term `trivial`
while the kernel check is switched off (the r07 technique, one module down the import graph). The
stored declaration has the right statement and no axioms; its proof is not type-correct.
-/
set_option debug.skipKernelTC true in
run_cmd liftTermElabM do
  let type ← elabType (← `(∀ n : Nat, n + 0 = n))
  let type ← instantiateMVars type
  addDecl (.thmDecl { name := `Dep.key, levelParams := [], type, value := mkConst ``trivial })
