import Lean

/-!
QED_LEAF statement-fidelity driver (advisory).

Two jobs, both on *elaborated* statements:

* `equiv`: for each pair (candidate, gold) of declarations, decide how the candidate's statement
  relates to the gold one: `identical` (alpha-equivalent), `definitional` (`isDefEq`), `equivalent`
  (both implications proved), `stronger` (candidate → gold only), `weaker` (gold → candidate only)
  or `unknown`. The implications are attempted with **logic-level tactics only** (`exact`,
  `apply … <;> assumption`, `simp only` with order/negation/commutation/currying lemmas). Arithmetic
  automation is deliberately excluded: any two *true* closed statements are logically equivalent, so
  a prover that may use arithmetic would "show" unrelated theorems equivalent. A proof only counts if
  it actually uses the hypothesis.

* `bench`: for each target theorem (the gold statement, with its proof in the environment), derive
  statement variants with known intent and run every checker on each:
  - *mutants* change the claim (drop a hypothesis, `≤`→`<`, swap sides, `∧`→`∨`, `∃`→`∀`,
    `=`→`≠`, a numeral ±1, …);
  - *controls* reword it without changing the meaning (`≤` written as `≥`, `≠` as `¬ =`, sides of
    `=` swapped, `∧`/`∨` commuted, hypotheses reordered or curried, double negation).
  Ground truth for a mutant is established separately and soundly: since the gold statement is a
  theorem, a mutant is a *verified* mistranslation when it is refuted (a kernel-checked `¬ V`, found
  by bounded automation or by evaluating it with `decide` on small values of its variables). A
  mutant that automation proves true is reported as such; the rest are `undetermined`.

The checkers reported per variant are `structural` (alpha-equivalence), `definitional` (`isDefEq`),
`equivalence` (the bounded logic-level prover above) and `vacuity` (contradictory hypotheses). The
driver only reports; nothing here can influence a Gate verdict.
-/

namespace QEDLeafFidelity
open Lean Meta Elab Term Tactic

/-! ### Budgets and tactic runs -/

/-- Run `x` with its own heartbeat budget (in thousands). Any failure — including a heartbeat
timeout, which is a runtime exception — yields `none` and the state is rolled back. -/
def budgeted (budget : Nat) (x : TermElabM α) : TermElabM (Option α) := do
  let s ← saveState
  let r ← tryCatchRuntimeEx
    (do
      let a ← withTheReader Core.Context (fun c => { c with maxHeartbeats := budget * 1000 })
        (Core.withCurrHeartbeats x)
      pure (some a))
    (fun _ => pure none)
  if r.isNone then s.restore
  return r

def parseTactic (script : String) : TermElabM (Option Syntax) := do
  match Parser.runParserCategory (← getEnv) `tactic script with
  | .ok stx => return some stx
  | .error _ => return none

/-- Close `goal` with `tac`; returns the proof only when it is complete, `sorry`-free and mvar-free. -/
def close? (budget : Nat) (goal : Expr) (tac : Syntax) : TermElabM (Option Expr) := do
  let r ← budgeted budget do
    let g ← mkFreshExprMVar goal
    let (remaining, _) ← Elab.runTactic g.mvarId! tac
    if !remaining.isEmpty then throwError "goals remain"
    let pf ← instantiateMVars g
    if pf.hasSorry || pf.hasExprMVar then throwError "incomplete proof"
    return pf
  return r

/-- Logic-level normalisation: order, negation, commutation, currying. No arithmetic. -/
def normLemmas : String :=
  "ge_iff_le, gt_iff_lt, ne_eq, Classical.not_not, and_imp, and_comm, or_comm, eq_comm"

/-- Proves `goal` from a hypothesis named `h` using logic-level steps only. -/
def shallowScript : String :=
  "first\n" ++
  "  | exact h\n" ++
  "  | (intros; apply h <;> assumption)\n" ++
  "  | (intros; apply h <;> first | assumption | (constructor <;> assumption))\n" ++
  s!"  | (simp only [{normLemmas}] at h ⊢ <;> first | exact h | (intros; apply h <;> assumption))\n" ++
  s!"  | (intros; simp only [{normLemmas}] at * <;> first | exact h | (apply h <;> assumption) | assumption)"

/-- Arithmetic automation, used only to establish ground truth (truth of a variant), never by a checker. -/
def strongScript : String := "first | omega | decide | simp_all | (simp_all <;> omega)"

/-- `A → B` by logic-level steps; the proof must use the hypothesis. -/
def implies (budget : Nat) (tac : Syntax) (a b : Expr) : TermElabM Bool := do
  let r ← budgeted budget do
    withLocalDeclD `h a fun h => do
      match ← close? budget b tac with
      | some pf => return pf.containsFVar h.fvarId!
      | none => return false
  return r.getD false

/-! ### Checkers -/

def structural (v t : Expr) : String := if v == t then "identical" else "different"

def definitional (budget : Nat) (v t : Expr) : TermElabM String := do
  match ← budgeted budget (withTransparency .default (isDefEq v t)) with
  | some true => return "defeq"
  | some false => return "not-defeq"
  | none => return "timeout"

def relation (fwd bwd : Bool) : String :=
  match fwd, bwd with
  | true, true => "equivalent"
  | true, false => "stronger"
  | false, true => "weaker"
  | false, false => "unknown"

/-- `contradictory` when bounded automation derives `False` from the statement's binders. -/
def vacuity (budget : Nat) (strong : Syntax) (v : Expr) : TermElabM String := do
  let r ← budgeted budget do
    forallTelescope v fun _ _ => do
      return (← close? budget (mkConst ``False) strong).isSome
  match r with
  | some true => return "contradictory"
  | some false => return "consistent"
  | none => return "unknown"

/-! ### Ground truth: is a variant true or false? -/

def smallValues (t : Expr) : MetaM (Option (List Expr)) := do
  let t ← whnfR t
  if t.isConstOf ``Nat then return some ([0, 1, 2, 3, 4, 5, 7, 10].map mkNatLit)
  if t.isConstOf ``Int then return some (([-3, -2, -1, 0, 1, 2, 3, 5] : List Int).map toExpr)
  if t.isConstOf ``Bool then return some [mkConst ``Bool.true, mkConst ``Bool.false]
  return none

def cartesian : List (List Expr) → List (List Expr)
  | [] => [[]]
  | d :: ds => (cartesian ds).flatMap fun rest => d.map (· :: rest)

/-- Search small values of the statement's data variables for a counterexample checked by `decide`. -/
def counterexample (budget : Nat) (v : Expr) : TermElabM (Option String) := do
  let some decideTac ← parseTactic "decide" | return none
  let r ← budgeted (budget * 4) do
    forallTelescope v fun xs body => do
      let mut data : Array Expr := #[]
      let mut domains : List (List Expr) := []
      for x in xs do
        if !(← isProp (← inferType x)) then
          match ← smallValues (← inferType x) with
          | some vals => data := data.push x; domains := domains ++ [vals]
          | none => return none
      if data.size > 4 then return none
      let props := xs.filter fun x => !data.contains x
      let closed ← mkForallFVars props body
      for vals in (cartesian domains).take 512 do
        let p := closed.replaceFVars data vals.toArray
        if p.hasFVar then continue
        if (← close? budget (mkNot p) decideTac).isSome then
          let shown ← vals.mapM fun e => do pure (toString (← ppExpr e))
          let names ← data.toList.mapM fun x => do pure (toString (← x.fvarId!.getUserName))
          return some (String.intercalate ", " ((names.zip shown).map fun (n, s) => s!"{n} := {s}"))
      return none
  return r.join

/-- `refuted`, `proved` or `undetermined`, with a witness when refuted. -/
def truth (budget : Nat) (strong : Syntax) (v : Expr) : TermElabM (String × String) := do
  if (← close? budget (mkNot v) strong).isSome then return ("refuted", "automation proves the negation")
  if let some cex ← counterexample budget v then return ("refuted", s!"counterexample: {cex}")
  let proved ← budgeted budget do
    forallTelescope v fun _ body => do return (← close? budget body strong).isSome
  if proved == some true then return ("proved", "automation proves the variant")
  return ("undetermined", "")

/-! ### Variant generators -/

structure Op where
  label : String
  kind : String                         -- "mutant" | "control"
  apply : Expr → MetaM (Option Expr)

def relSwap (c : Name) : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity c 4 then
    let a := e.getAppArgs
    return some (mkAppN e.getAppFn #[a[0]!, a[1]!, a[3]!, a[2]!])
  return none

def relTo (fromC toC : Name) (flip : Bool) : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity fromC 4 then
    let a := e.getAppArgs
    let (x, y) := if flip then (a[3]!, a[2]!) else (a[2]!, a[3]!)
    return some (mkAppN (.const toC e.getAppFn.constLevels!) #[a[0]!, a[1]!, x, y])
  return none

def relToMkApp (fromC toC : Name) : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity fromC 4 then
    let a := e.getAppArgs
    try return some (← mkAppM toC #[a[2]!, a[3]!]) catch _ => return none
  return none

def eqTo (fromC toC : Name) (swap : Bool) : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity fromC 3 then
    let a := e.getAppArgs
    let (x, y) := if swap then (a[2]!, a[1]!) else (a[1]!, a[2]!)
    return some (mkApp3 (.const toC e.getAppFn.constLevels!) a[0]! x y)
  return none

def neAsNotEq : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity ``Ne 3 then
    let a := e.getAppArgs
    return some (mkNot (mkApp3 (.const ``Eq e.getAppFn.constLevels!) a[0]! a[1]! a[2]!))
  return none

def connective (fromC toC : Name) (swap : Bool) : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity fromC 2 then
    let a := e.getAppArgs
    let (x, y) := if swap then (a[1]!, a[0]!) else (a[0]!, a[1]!)
    return some (mkApp2 (.const toC []) x y)
  return none

def existsToForall : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity ``Exists 2 then
    match e.getAppArgs[1]! with
    | .lam n t b bi => return some (.forallE n t b bi)
    | p => return some (.forallE `x e.getAppArgs[0]! (mkApp p (.bvar 0)) .default)
  return none

def forallToExists : Expr → MetaM (Option Expr) := fun e => do
  match e with
  | .forallE n t b bi =>
    if !b.hasLooseBVar 0 || t.hasLooseBVars then return none
    if ← isProp t then return none
    try
      let u ← getLevel t
      return some (mkApp2 (.const ``Exists [u]) t (.lam n t b bi))
    catch _ => return none
  | _ => return none

def natLit (f : Nat → Option Nat) : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity ``OfNat.ofNat 3 then
    match e.getAppArgs[1]! with
    | .lit (.natVal n) =>
      match f n with
      | some m => try return some (← mkNumeral (e.getAppArgs[0]!) m) catch _ => return none
      | none => return none
    | _ => return none
  return none

def subtermOps : List Op := [
  { label := "≤ → <", kind := "mutant", apply := relToMkApp ``LE.le ``LT.lt },
  { label := "< → ≤", kind := "mutant", apply := relToMkApp ``LT.lt ``LE.le },
  { label := "≤ sides swapped", kind := "mutant", apply := relSwap ``LE.le },
  { label := "< sides swapped", kind := "mutant", apply := relSwap ``LT.lt },
  { label := "= → ≠", kind := "mutant", apply := eqTo ``Eq ``Ne false },
  { label := "≠ → =", kind := "mutant", apply := eqTo ``Ne ``Eq false },
  { label := "∧ → ∨", kind := "mutant", apply := connective ``And ``Or false },
  { label := "∨ → ∧", kind := "mutant", apply := connective ``Or ``And false },
  { label := "∃ → ∀", kind := "mutant", apply := existsToForall },
  { label := "∀ → ∃", kind := "mutant", apply := forallToExists },
  { label := "numeral +1", kind := "mutant", apply := natLit fun n => some (n + 1) },
  { label := "numeral −1", kind := "mutant", apply := natLit fun n => if n = 0 then none else some (n - 1) },
  { label := "≤ written as ≥", kind := "control", apply := relTo ``LE.le ``GE.ge true },
  { label := "< written as >", kind := "control", apply := relTo ``LT.lt ``GT.gt true },
  { label := "≠ written as ¬ =", kind := "control", apply := neAsNotEq },
  { label := "= sides swapped", kind := "control", apply := eqTo ``Eq ``Eq true },
  { label := "∧ commuted", kind := "control", apply := connective ``And ``And true },
  { label := "∨ commuted", kind := "control", apply := connective ``Or ``Or true } ]

/-- Apply `op` at the `k`-th (0-based) subterm where it applies; returns the variant (if that
position exists) and the number of applicable positions seen. -/
def mutateAt (op : Op) (k : Nat) (value : Expr) : MetaM (Option Expr × Nat) := do
  let counter ← IO.mkRef 0
  let hit ← IO.mkRef false
  let result ← Meta.transform value (pre := fun sub => do
    match ← op.apply sub with
    | none => return .continue
    | some replaced =>
      let i ← counter.get
      counter.set (i + 1)
      if i == k then
        hit.set true
        return .done replaced
      else
        return .continue)
  return (if ← hit.get then some result else none, ← counter.get)

/-- Hypotheses (Prop binders) that nothing after them mentions. -/
def independentHyps (xs : Array Expr) (body : Expr) : MetaM (Array Nat) := do
  let mut out := #[]
  for i in [:xs.size] do
    let x := xs[i]!
    if !(← isProp (← inferType x)) then continue
    if body.containsFVar x.fvarId! then continue
    let mut used := false
    for j in [i+1:xs.size] do
      if (← inferType xs[j]!).containsFVar x.fvarId! then used := true
    if !used then out := out.push i
  return out

/-- Variants built on the statement's top-level telescope: dropped, reordered, curried hypotheses
and a doubly negated conclusion. Returns (label, kind, variant). -/
def telescopeVariants (t : Expr) : MetaM (List (String × String × Expr)) := do
  forallTelescope t fun xs body => do
    let hyps ← independentHyps xs body
    let mut out : List (String × String × Expr) := []
    for i in hyps do
      out := out ++ [("hypothesis dropped", "mutant", ← mkForallFVars (xs.eraseIdxIfInBounds i) body)]
    for i in hyps do
      if hyps.contains (i + 1) && i + 1 < xs.size then
        let a := xs[i]!
        let b := xs[i + 1]!
        if (← inferType b).containsFVar a.fvarId! then continue
        let swapped := (xs.set! i b).set! (i + 1) a
        out := out ++ [("hypotheses reordered", "control", ← mkForallFVars swapped body)]
        let rest ← mkForallFVars (xs.extract (i + 2) xs.size) body
        let both := mkAnd (← inferType a) (← inferType b)
        let curried := mkForall `h .default both rest
        out := out ++ [("hypotheses curried", "control", ← mkForallFVars (xs.extract 0 i) curried)]
    out := out ++ [("double negation", "control", ← mkForallFVars xs (mkNot (mkNot body)))]
    return out

/-! ### Rows -/

def ppTrunc (e : Expr) : MetaM String := do
  let s := toString (← ppExpr e)
  return if s.length > 400 then toString (s.take 400) ++ "…" else s

structure Tacs where
  shallow : Syntax
  strong : Syntax

def checks (budget : Nat) (tacs : Tacs) (v t : Expr) : TermElabM (List (String × Json)) := do
  let fwd ← implies budget tacs.shallow v t
  let bwd ← implies budget tacs.shallow t v
  return [("structural", toJson (structural v t)), ("definitional", toJson (← definitional budget v t)),
          ("forward", toJson fwd), ("backward", toJson bwd), ("equivalence", toJson (relation fwd bwd)),
          ("vacuity", toJson (← vacuity budget tacs.strong v))]

def variantRow (budget : Nat) (tacs : Tacs) (target : Name) (t : Expr) (label kind : String) (pos : Nat) (v : Expr)
    : TermElabM Json := do
  let base := [("target", toJson target.toString), ("operator", toJson label), ("kind", toJson kind),
               ("position", toJson pos)]
  let ok ← budgeted budget do
    check v
    return (← isProp v)
  if ok != some true then
    return Json.mkObj (base ++ [("wellformed", toJson false)])
  let cs ← checks budget tacs v t
  let (verdict, evidence) ← if kind == "mutant" then truth budget tacs.strong v else pure ("equivalent-by-construction", "")
  return Json.mkObj (base ++ [("wellformed", toJson true), ("statement", toJson (← ppTrunc v))] ++ cs ++
    [("truth", toJson verdict), ("truth_evidence", toJson evidence)])

def benchTarget (budget : Nat) (tacs : Tacs) (maxPositions : Nat) (target : Name) : TermElabM (List Json) := do
  let env ← getEnv
  let some ci := env.find? target
    | return [Json.mkObj [("target", toJson target.toString), ("error", toJson "declaration not found")]]
  let .thmInfo _ := ci
    | return [Json.mkObj [("target", toJson target.toString), ("error", toJson "not a theorem")]]
  let t := ci.type
  let mut rows : List Json := []
  for op in subtermOps do
    let mut k := 0
    let mut positions := 1
    while k < positions && k < maxPositions do
      let (v?, seen) ← mutateAt op k t
      positions := seen
      if let some v := v? then
        rows := rows ++ [← variantRow budget tacs target t op.label op.kind k v]
      k := k + 1
  let tele ← telescopeVariants t
  let mut seen : List (String × Nat) := []
  for (label, kind, v) in tele do
    let pos := (seen.filter (·.1 == label)).length
    seen := seen ++ [(label, pos)]
    if pos < maxPositions then
      rows := rows ++ [← variantRow budget tacs target t label kind pos v]
  return rows

def equivPair (budget : Nat) (tacs : Tacs) (cand gold : Name) : TermElabM Json := do
  let env ← getEnv
  let base := [("candidate", toJson cand.toString), ("gold", toJson gold.toString)]
  let (some c, some g) := (env.find? cand, env.find? gold)
    | return Json.mkObj (base ++ [("error", toJson "declaration not found")])
  let fwd ← implies budget tacs.shallow c.type g.type
  let bwd ← implies budget tacs.shallow g.type c.type
  let defeq ← definitional budget c.type g.type
  let rel := if structural c.type g.type == "identical" then "identical"
    else if defeq == "defeq" then "definitional"
    else relation fwd bwd
  return Json.mkObj (base ++ [("structural", toJson (structural c.type g.type)), ("definitional", toJson defeq),
    ("forward", toJson fwd), ("backward", toJson bwd), ("equivalence", toJson (relation fwd bwd)),
    ("vacuity", toJson (← vacuity budget tacs.strong c.type)), ("relation", toJson rel)])

end QEDLeafFidelity

/-! Entry point: compiled as the module `QEDLeafAdapterFidelity` before any candidate code is in scope;
the arguments arrive in `qedleaf-args.json` (see the note in `Extract.lean`). -/

namespace QEDLeafFidelity
open Lean

structure Args where
  mode : String
  targets : List String
  pairs : List (List String)
  maxPositions : Nat
  budget : Nat

def readArgs : IO Args := do
  let j ← IO.ofExcept (Json.parse (← IO.FS.readFile "qedleaf-args.json"))
  return { mode := ← IO.ofExcept (j.getObjValAs? String "mode"),
           targets := (j.getObjValAs? (List String) "targets").toOption.getD [],
           pairs := (j.getObjValAs? (List (List String)) "pairs").toOption.getD [],
           maxPositions := (j.getObjValAs? Nat "max_positions").toOption.getD 2,
           budget := (j.getObjValAs? Nat "budget").toOption.getD 200 }

end QEDLeafFidelity

syntax (name := qedLeafFidelityCmd) "qed_leaf_fidelity" : command

open Lean Elab Command in
elab_rules : command
  | `(qed_leaf_fidelity) => do
    let a ← liftTermElabM do return (← QEDLeafFidelity.readArgs)
    let rows ← liftTermElabM do
      let some shallow ← QEDLeafFidelity.parseTactic QEDLeafFidelity.shallowScript
        | throwError "fidelity: cannot parse the logic-level tactic script"
      let some strong ← QEDLeafFidelity.parseTactic QEDLeafFidelity.strongScript
        | throwError "fidelity: cannot parse the automation script"
      let tacs : QEDLeafFidelity.Tacs := { shallow, strong }
      if a.mode == "equiv" then
        a.pairs.mapM fun p => match p with
          | [c, g] => QEDLeafFidelity.equivPair a.budget tacs c.toName g.toName
          | _ => pure (Json.mkObj [("error", toJson "pair must be [candidate, gold]")])
      else
        a.targets.foldlM (init := ([] : List Json)) fun acc t => do
          return acc ++ (← QEDLeafFidelity.benchTarget a.budget tacs a.maxPositions t.toName)
    logInfo ("QED_LEAF_FIDELITY=" ++ (Json.arr rows.toArray).compress)
