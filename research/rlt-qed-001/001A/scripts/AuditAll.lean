import Lean
import QEDLeafPolicy
/-! RLT-QED-001A audit: every theorem of the decision-policy module, enumerated from the environment. -/
open Lean Elab Command
run_cmd do
  let env ← getEnv
  let mut n : Nat := 0
  for (name, ci) in env.constants.toList do
    if let .thmInfo _ := ci then
      if let some i := env.getModuleIdxFor? name then
        if env.header.moduleNames[i.toNat]! == `QEDLeafPolicy.Theorems && !name.isInternal then
          let ax ← liftCoreM (collectAxioms name)
          n := n + 1
          logInfo m!"THEOREM {name} AXIOMS {(ax.map toString).qsort (· < ·)}"
  logInfo m!"COUNT {n}"
