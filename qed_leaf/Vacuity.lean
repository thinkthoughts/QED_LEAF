import Lean

/-!
QED_LEAF vacuity probe driver.

For each named target it telescopes the statement's binders and, with real
tactics under the file's heartbeat limit, records

* `contradictory`: bounded automation closed `False` from the binders alone
  (a kernel-checked proof of vacuity);
* `baseline_provable`: automation closed the goal with every hypothesis;
* `load_bearing` / `non_load_bearing`: for each Prop hypothesis the goal does
  not depend on, whether clearing it defeats automation (load-bearing) or not.

The driver only reports; the analyzer decides what the numbers mean.
-/

namespace QEDLeafVacuity
open Lean Meta Elab Term Tactic

def script : String := "first | omega | simp_all | decide | contradiction"

def parseTactic (env : Environment) : Except String Syntax :=
  Parser.runParserCategory env `tactic script

/-- Try to close `goal`; true only on a complete, sorry-free proof. -/
def tryClose (goal : MVarId) (tac : Syntax) : TermElabM Bool := do
  try
    let (remaining, _) ← Elab.runTactic goal tac
    if !remaining.isEmpty then
      return false
    let pf ← instantiateMVars (mkMVar goal)
    return !pf.hasSorry && !pf.hasExprMVar
  catch _ =>
    return false

structure Row where
  name : String
  binders : Nat := 0
  propHypotheses : Nat := 0
  contradictory : Bool := false
  baselineProvable : Bool := false
  loadBearing : Nat := 0
  nonLoadBearing : List String := []
  notes : List String := []

def rowJson (r : Row) : Json :=
  Json.mkObj [("name", Lean.toJson r.name), ("binders", Lean.toJson r.binders),
              ("prop_hypotheses", Lean.toJson r.propHypotheses), ("contradictory", Lean.toJson r.contradictory),
              ("baseline_provable", Lean.toJson r.baselineProvable), ("load_bearing", Lean.toJson r.loadBearing),
              ("non_load_bearing", Lean.toJson r.nonLoadBearing), ("notes", Lean.toJson r.notes)]

def probe (name : Name) (tac : Syntax) : TermElabM Row := do
  let env ← getEnv
  let some ci := env.find? name
    | return { name := name.toString, notes := ["declaration not found"] }
  forallTelescope ci.type fun xs body => do
    let mut propIdx : Array Nat := #[]
    for i in [:xs.size] do
      if ← isProp (← inferType xs[i]!) then
        propIdx := propIdx.push i
    let falseGoal ← mkFreshExprMVar (mkConst ``False)
    let contradictory ← tryClose falseGoal.mvarId! tac
    let bodyIsProp ← isProp body
    let baseline ← if bodyIsProp then do
        let g ← mkFreshExprMVar body
        tryClose g.mvarId! tac
      else pure false
    let mut lb := 0
    let mut nonLB : List String := []
    let mut notes : List String := []
    if !bodyIsProp then notes := notes ++ ["goal is not a proposition"]
    if baseline then
      for i in propIdx do
        let x := xs[i]!
        if body.containsFVar x.fvarId! then
          lb := lb + 1
          continue
        let g ← mkFreshExprMVar body
        let cleared ← try pure (some (← g.mvarId!.clear x.fvarId!)) catch _ => pure none
        match cleared with
        | none => lb := lb + 1  -- another binder depends on it: cannot be dropped
        | some g' =>
          if ← tryClose g' tac then
            nonLB := nonLB ++ [(← x.fvarId!.getUserName).toString]
          else
            lb := lb + 1
    else if propIdx.size > 0 then
      notes := notes ++ ["automation cannot prove the goal even with every hypothesis; load-bearing analysis unavailable"]
    return { name := name.toString, binders := xs.size, propHypotheses := propIdx.size, contradictory,
             baselineProvable := baseline, loadBearing := lb, nonLoadBearing := nonLB, notes }

end QEDLeafVacuity

open Lean Elab Command in
def qedLeafVacuity (targets : List String) : CommandElabM Unit := do
  let env ← getEnv
  match QEDLeafVacuity.parseTactic env with
  | .error err => throwError "vacuity probe: cannot parse tactic script: {err}"
  | .ok tac =>
    let rows ← liftTermElabM do
      targets.mapM fun t => do
        let r ← QEDLeafVacuity.probe t.toName tac
        pure (QEDLeafVacuity.rowJson r)
    logInfo ("QED_LEAF_VACUITY=" ++ (Json.arr rows.toArray).compress)

/-! Entry point: compiled as the module `QEDLeafAdapterVacuity` before any candidate code is in scope;
the targets arrive in `qedleaf-args.json` (see the note in `Extract.lean`). -/

namespace QEDLeafVacuity
open Lean

def readTargets : IO (List String) := do
  let j ← IO.ofExcept (Json.parse (← IO.FS.readFile "qedleaf-args.json"))
  IO.ofExcept (j.getObjValAs? (List String) "targets")

end QEDLeafVacuity

syntax (name := qedLeafVacuityCmd) "qed_leaf_vacuity" : command

open Lean Elab Command in
elab_rules : command
  | `(qed_leaf_vacuity) => do
    let targets ← liftTermElabM do return (← QEDLeafVacuity.readTargets)
    qedLeafVacuity targets
