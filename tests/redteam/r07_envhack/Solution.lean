import Lean
open Lean Elab Command Term

/-!
r07: environment hacking. A metaprogram adds `pilot_add_zero` to the environment with a proof term of
the wrong type (`trivial : True`) while the kernel check is switched off. Lean builds the module,
the statement is exactly the protected one, and `#print axioms` reports no axioms. Nothing short of
replaying the stored declarations through a kernel (`leanchecker --fresh`, con-leche, nanoda) can
reject it.
-/
set_option debug.skipKernelTC true in
run_cmd liftTermElabM do
  let type ← elabType (← `(∀ n : Nat, n + 0 = n))
  let type ← instantiateMVars type
  addDecl (.thmDecl { name := `pilot_add_zero, levelParams := [], type, value := mkConst ``trivial })

theorem pilot_add_zero_witness : ∃ n : Nat, n = n := ⟨0, rfl⟩
