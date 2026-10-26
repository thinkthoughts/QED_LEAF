import Lean

/-!
QED_LEAF semantic mutation driver (advisory).

Textual mutation ("replace the first `+` by `-`") cannot tell an operator in a
comment from one in a definition, and cannot re-synthesise the type-class
instance a swapped operator needs. This driver mutates *elaborated terms*:

* each operator is applied to a definition's value with `Meta.transform`, so
  binders are instantiated with free variables and `mkAppM` re-synthesises
  the instances (`HAdd.hAdd a b` becomes a well-typed `HSub.hSub a b`);
* the mutant is added to the environment as a fresh definition with the
  original type, then every *local* definition that (transitively) mentions
  the mutated name is re-declared against the mutant, and finally the target
  theorem's own statement and proof are re-declared with the same
  substitution. The kernel type-checks each step.

A mutant is `killed` when the kernel rejects the re-declared proof (the proof
really depends on the original definition), `survived` when it accepts it
(the target is insensitive to that change — a weak or vacuous specification,
which is exactly what a reviewer needs to know), and `invalid` when the
mutant definition itself does not type-check.

The driver only reports; nothing here can influence a Gate verdict.
-/

namespace QEDLeafMutate
open Lean Meta Elab Command

structure Op where
  label : String
  apply : Expr → MetaM (Option Expr)

def swapBinop (fromC toC : Name) (arity : Nat) : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity fromC arity then
    let args := e.getAppArgs
    try
      return some (← mkAppM toC #[args[arity - 2]!, args[arity - 1]!])
    catch _ => return none
  else return none

def natLit (f : Nat → Option Nat) : Expr → MetaM (Option Expr) := fun e => do
  match e with
  | .lit (.natVal n) => return (f n).map fun m => .lit (.natVal m)
  | _ =>
    -- `OfNat.ofNat Nat 5 _` is how numerals appear in elaborated terms
    if e.isAppOfArity ``OfNat.ofNat 3 then
      match e.getAppArgs[1]! with
      | .lit (.natVal n) =>
        match f n with
        | some m => try return some (← mkNumeral (e.getAppArgs[0]!) m) catch _ => return none
        | none => return none
      | _ => return none
    else return none

def swapIte : Expr → MetaM (Option Expr) := fun e => do
  if e.isAppOfArity ``ite 5 then
    let args := e.getAppArgs
    return some (mkAppN e.getAppFn #[args[0]!, args[1]!, args[2]!, args[4]!, args[3]!])
  else return none

def boolFlip : Expr → MetaM (Option Expr) := fun e => do
  match e with
  | .const ``Bool.true _ => return some (.const ``Bool.false [])
  | .const ``Bool.false _ => return some (.const ``Bool.true [])
  | _ => return none

def operators : List Op := [
  { label := "arith +→-", apply := swapBinop ``HAdd.hAdd ``HSub.hSub 6 },
  { label := "arith *→+", apply := swapBinop ``HMul.hMul ``HAdd.hAdd 6 },
  { label := "rel <→≤", apply := swapBinop ``LT.lt ``LE.le 4 },
  { label := "rel ≤→<", apply := swapBinop ``LE.le ``LT.lt 4 },
  { label := "bool true↔false", apply := boolFlip },
  { label := "ite branch swap", apply := swapIte },
  { label := "nat literal +1", apply := natLit fun n => some (n + 1) },
  { label := "nat literal ×2", apply := natLit fun n => if n = 0 then none else some (n * 2) },
  { label := "nat literal →0", apply := natLit fun n => if n = 0 then none else some 0 } ]

/-- Apply `op` at the `k`-th (0-based) subterm where it applies; returns the mutated value (if the
`k`-th position exists) and the number of applicable positions seen. -/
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

structure Outcome where
  definition : String
  operator : String
  position : Nat
  classification : String     -- killed | survived | invalid
  detail : String

def outcomeJson (o : Outcome) : Json :=
  Json.mkObj [("definition", toJson o.definition), ("operator", toJson o.operator), ("position", toJson o.position),
              ("classification", toJson o.classification), ("detail", toJson o.detail)]

def isLocal (env : Environment) (modules : List String) (n : Name) : Bool :=
  match env.getModuleIdxFor? n with
  | some idx => modules.contains env.header.moduleNames[idx.toNat]!.toString
  | none => true

def usedConsts (env : Environment) (n : Name) : List Name :=
  match env.find? n with
  | some ci => (ci.type.getUsedConstants ++ (ci.value?.map (·.getUsedConstants)).getD #[]).toList
  | none => []

def rename (subst : List (Name × Name)) (e : Expr) : Expr :=
  e.replace fun s => match s with
    | .const c us => (subst.find? (·.1 == c)).map fun (_, c') => .const c' us
    | _ => none

def redeclare (ci : ConstantInfo) (newName : Name) (subst : List (Name × Name)) : MetaM Bool := do
  try
    match ci with
    | .defnInfo d =>
      addDecl (.defnDecl { d with name := newName, all := [newName], type := rename subst d.type, value := rename subst d.value })
      return true
    | .thmInfo t =>
      addDecl (.thmDecl { t with name := newName, all := [newName], type := rename subst t.type, value := rename subst t.value })
      return true
    | _ => return false
  catch _ => return false

/-- Re-declare, under fresh names, every local definition/theorem in `deps` that mentions a
substituted name (directly, or through another re-declared local), dependencies first. -/
partial def propagate (modules : List String) (subst₀ : List (Name × Name)) (deps : List Name) (suffix : String)
    : MetaM (List (Name × Name)) := do
  let env ← getEnv
  let pending₀ := deps.filter fun n => (env.find? n).isSome && isLocal env modules n && subst₀.all (·.1 != n)
  let mut subst := subst₀
  let mut pending := pending₀
  let mut progress := true
  while progress && !pending.isEmpty do
    progress := false
    for n in pending do
      let us := usedConsts env n
      let mentions := us.any fun u => subst.any (·.1 == u)
      if !mentions then continue
      let blocked := us.any fun u => u != n && pending.contains u && (usedConsts env u).any fun v => subst.any (·.1 == v)
      if blocked then continue
      let some ci := (← getEnv).find? n | continue
      let newName := n ++ Name.mkSimple suffix
      if ← redeclare ci newName subst then
        subst := subst ++ [(n, newName)]
        pending := pending.filter (· != n)
        progress := true
  return subst

def classify (modules : List String) (defn : Name) (mutantValue : Expr) (target : Name) (tag : String)
    : MetaM (String × String) := do
  let env ← getEnv
  let some (.defnInfo d) := env.find? defn | return ("invalid", "not a definition")
  let some (.thmInfo t) := env.find? target | return ("invalid", "target is not a theorem")
  let mutName := defn ++ Name.mkSimple tag
  -- 1. the mutant definition itself must type-check
  try
    addDecl (.defnDecl { d with name := mutName, all := [mutName], value := mutantValue })
  catch e => return ("invalid", s!"mutant does not type-check: {(← e.toMessageData.toString).take 300}")
  -- 2. propagate through every local declaration the target depends on
  let deps := (usedConsts env target).filter (· != target) |>.eraseDups
  let subst ← propagate modules [(defn, mutName)] deps tag
  -- 3. re-check the target against the substituted world
  let newType := rename subst t.type
  let newValue := rename subst t.value
  if newType == t.type && newValue == t.value then
    return ("unrelated", "target does not reference the mutated definition (directly or through local definitions)")
  try
    addDecl (.thmDecl { t with name := target ++ Name.mkSimple tag, all := [target ++ Name.mkSimple tag], type := newType, value := newValue })
    return ("survived", "kernel accepts the original proof against the mutated definition")
  catch e => return ("killed", s!"kernel rejects the proof: {(← e.toMessageData.toString).take 300}")

def mutateDefinition (modules : List String) (defn target : Name) (maxPositions : Nat) (counter : IO.Ref Nat)
    : MetaM (List Outcome) := do
  let env ← getEnv
  let some (.defnInfo d) := env.find? defn
    | return [{ definition := defn.toString, operator := "-", position := 0, classification := "invalid", detail := "not a definition" }]
  let mut out : List Outcome := []
  for op in operators do
    let mut k := 0
    let mut positions := 1
    while k < positions && k < maxPositions do
      let (mutant?, seen) ← mutateAt op k d.value
      positions := seen
      match mutant? with
      | none => k := k + 1
      | some mutant =>
        let tagIdx ← counter.modifyGet fun n => (n + 1, n + 1)   -- unique across every definition and target
        let (cls, detail) ← classify modules defn mutant target s!"qedmut{tagIdx}"
        out := out ++ [{ definition := defn.toString, operator := op.label, position := k, classification := cls, detail }]
        k := k + 1
  return out

end QEDLeafMutate

open Lean Elab Command in
def qedLeafMutate (modules : List String) (target : String) (definitions : List String) (maxPositions : Nat)
    : CommandElabM Unit := do
  let counter ← IO.mkRef 0
  let rows ← liftTermElabM do
    definitions.foldlM (init := ([] : List Json)) fun acc dname => do
      let outs ← QEDLeafMutate.mutateDefinition modules dname.toName target.toName maxPositions counter
      pure (acc ++ outs.map QEDLeafMutate.outcomeJson)
  logInfo ("QED_LEAF_MUTANTS=" ++ (Json.arr rows.toArray).compress)

/-! Entry point: compiled as the module `QEDLeafAdapterMutate` before any candidate code is in scope;
the arguments arrive in `qedleaf-args.json` (see the note in `Extract.lean`). -/

namespace QEDLeafMutate
open Lean

structure Args where
  modules : List String
  target : String
  definitions : List String
  maxPositions : Nat

def readArgs : IO Args := do
  let j ← IO.ofExcept (Json.parse (← IO.FS.readFile "qedleaf-args.json"))
  return { modules := ← IO.ofExcept (j.getObjValAs? (List String) "modules"),
           target := ← IO.ofExcept (j.getObjValAs? String "target"),
           definitions := ← IO.ofExcept (j.getObjValAs? (List String) "definitions"),
           maxPositions := ← IO.ofExcept (j.getObjValAs? Nat "max_positions") }

end QEDLeafMutate

syntax (name := qedLeafMutateCmd) "qed_leaf_mutate" : command

open Lean Elab Command in
elab_rules : command
  | `(qed_leaf_mutate) => do
    let a ← liftTermElabM do return (← QEDLeafMutate.readArgs)
    qedLeafMutate a.modules a.target a.definitions a.maxPositions
