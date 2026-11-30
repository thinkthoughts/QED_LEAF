import Lean

/-!
QED_LEAF semantic adapter.

Runs inside the Gate's sandboxed workspace (or the analyzer's isolated run
directory) after the candidate has been built. It reports, for every
declaration of the listed modules and for every additional name it is asked
about (the export-derived closure of the targets), the facts the policy needs:

* kind, module, universe levels, pretty type;
* `type_canon` / `value_canon`: a *canonical structural serialisation* of the
  type (and, for definitions, the value) — de Bruijn indices, binder names and
  binder info dropped, `mdata` transparent, universe parameters renamed by
  position. Two declarations state the same proposition exactly when their
  `type_canon` strings agree; this is what `statement-match` and
  `definition-hole` compare;
* transitive axioms via Lean's own `collectAxioms` (cross-checked by the Gate
  against the axioms it computed from the export);
* `type_axioms`: the axioms reachable from the *statement alone* (the type's
  constant closure). A `sorry` here means the statement is built on an
  unproved definition — the protected-spec audit refuses it;
* sizes (unique subterms) of the type and value;
* execution-trust boundaries the export cannot show: `implemented_by`,
  `@[extern]`, `unsafe`, and `partial` (an opaque constant implemented by an
  unsafe one).

The adapter only *reports*; it never decides anything.
-/

namespace QEDLeafExtract
open Lean

/-- Universe parameters are renamed by their position in the declaration. -/
partial def canonLevel (params : List Name) : Level → String
  | .zero => "0"
  | .succ l => "s(" ++ canonLevel params l ++ ")"
  | .max a b => "max(" ++ canonLevel params a ++ "," ++ canonLevel params b ++ ")"
  | .imax a b => "imax(" ++ canonLevel params a ++ "," ++ canonLevel params b ++ ")"
  | .param n => match params.idxOf? n with
    | some i => "u" ++ toString i
    | none => "u?" ++ n.toString
  | .mvar _ => "?m"

/-- Canonical structural serialisation with sharing-aware memoisation. -/
partial def canonExpr (params : List Name) (e : Expr) : StateM (Std.HashMap Expr String) String := do
  if let some s := (← get).get? e then
    return s
  let s ← match e with
    | .bvar i => pure ("#" ++ toString i)
    | .fvar _ => pure "?fvar"
    | .mvar _ => pure "?mvar"
    | .sort u => pure ("S(" ++ canonLevel params u ++ ")")
    | .const n us => pure ("C(" ++ n.toString ++ "[" ++ ",".intercalate (us.map (canonLevel params)) ++ "])")
    | .app f a => do pure ("A(" ++ (← canonExpr params f) ++ "," ++ (← canonExpr params a) ++ ")")
    | .lam _ t b _ => do pure ("L(" ++ (← canonExpr params t) ++ "," ++ (← canonExpr params b) ++ ")")
    | .forallE _ t b _ => do pure ("P(" ++ (← canonExpr params t) ++ "," ++ (← canonExpr params b) ++ ")")
    | .letE _ t v b _ => do
        pure ("E(" ++ (← canonExpr params t) ++ "," ++ (← canonExpr params v) ++ "," ++ (← canonExpr params b) ++ ")")
    | .lit (.natVal n) => pure ("N" ++ toString n)
    | .lit (.strVal s) => pure ("T" ++ toString (repr s))
    | .mdata _ b => canonExpr params b
    | .proj s i b => do pure ("J(" ++ s.toString ++ "," ++ toString i ++ "," ++ (← canonExpr params b) ++ ")")
  modify (·.insert e s)
  return s

def canon (params : List Name) (e : Expr) : String :=
  (canonExpr params e).run' {}

/-- Number of distinct subterms. -/
partial def sizeShared (e : Expr) : StateM (Std.HashSet Expr) Unit := do
  if (← get).contains e then return
  modify (·.insert e)
  match e with
  | .app f a => sizeShared f; sizeShared a
  | .lam _ t b _ | .forallE _ t b _ => sizeShared t; sizeShared b
  | .letE _ t v b _ => sizeShared t; sizeShared v; sizeShared b
  | .mdata _ b | .proj _ _ b => sizeShared b
  | _ => pure ()

def size (e : Expr) : Nat := ((sizeShared e).run {}).2.size

/-- Every constant reachable from the constants of `root` (through their types *and* values),
paired with the axioms among them. -/
partial def closureOf (env : Environment) (root : Expr) : Array Name × Array Name := Id.run do
  let mut seen : Std.HashSet Name := {}
  let mut names : Array Name := #[]
  let mut axioms : Array Name := #[]
  let mut stack : Array Name := root.getUsedConstants
  while !stack.isEmpty do
    let n := stack.back!
    stack := stack.pop
    if seen.contains n then continue
    seen := seen.insert n
    match env.find? n with
    | some (.axiomInfo _) => axioms := axioms.push n; names := names.push n
    | some ci =>
      names := names.push n
      stack := stack ++ ci.type.getUsedConstants
      if let some v := ci.value? then stack := stack ++ v.getUsedConstants
    | none => pure ()
  return (names.qsort (·.toString < ·.toString), axioms.qsort (·.toString < ·.toString))

/-- Whether `name` → `impl` is the `implemented_by` pair Lean itself generates for an inductive type's constructor
index (`Lean/Meta/Constructions/CtorIdx.lean`, Lean 4.37): `T.ctorIdx`, an ordinary definition by `casesOn` that the
kernel checks, implemented in compiled code by `T.ctorIdx._impl`, an unsafe definition that reads the runtime tag.
Verified, not assumed from the name: `T` is an inductive type, and the implementation's value names nothing but
`getObjTagNat` and what its own type names. A hand-written look-alike with any other body is not generated (cluster
job 14608 met 27 of the generated ones on the Riemann Hypothesis development, which a strict execution audit refused). -/
def generatedCtorIdx (env : Environment) (name impl : Name) : Bool :=
  match name with
  | .str ind "ctorIdx" =>
    (env.find? ind).any (·.isInductive) && impl == Name.str name "_impl" &&
    match env.find? impl with
    | some (.defnInfo v) =>
      let used := v.value.getUsedConstants
      let allowed := v.type.getUsedConstants
      v.safety == .unsafe && used.contains `getObjTagNat &&
        used.all fun c => c == `getObjTagNat || allowed.contains c
    | _ => false
  | _ => false

end QEDLeafExtract

open Lean Elab Command in
def qedLeafExtract (modules : List String) (extraNames : List String) (scanMarks : Bool := false) : CommandElabM Unit := do
  let env ← getEnv
  let mut rows : Array Json := #[]
  let wanted : List Name := extraNames.map String.toName
  let describe (name : Name) (ci : ConstantInfo) : CommandElabM Json := do
    let modName := match env.getModuleIdxFor? name with
      | some idx => env.header.moduleNames[idx.toNat]!.toString
      | none => "<current>"
    let axioms ← collectAxioms name
    let kind := match ci with
      | .thmInfo _ => "theorem"
      | .axiomInfo _ => "axiom"
      | .defnInfo _ => "definition"
      | .opaqueInfo _ => "opaque"
      | .inductInfo _ => "inductive"
      | .ctorInfo _ => "constructor"
      | .recInfo _ => "recursor"
      | .quotInfo _ => "quotient"
    let implBy := Compiler.implementedByAttr.getParam? env name
    let isExt := isExtern env name
    let isUnsafe := ci.isUnsafe
    -- A `partial def f` is an `opaque f` (a safe inhabitant) plus `f._unsafe_rec`, the real recursive code,
    -- linked by *name convention* only (Lean 4.33.1: no attribute on `f`), so the opaque constant that a proof
    -- reaches carries no mark of its own. The ledger needs the convention made explicit (red team r20).
    let unsafeRec := Compiler.mkUnsafeRecName name
    let partialImpl : Option Name := match ci with
      | .opaqueInfo _ => if env.contains unsafeRec then some unsafeRec else none
      | _ => none
    let isPartial := partialImpl.isSome || (match ci, implBy with
      | .opaqueInfo _, some impl => (env.find? impl).any (fun (c : ConstantInfo) => c.isUnsafe)
      | _, _ => false)
    let safety := match ci with
      | .defnInfo d => match d.safety with
        | .safe => "safe" | .unsafe => "unsafe" | .partial => "partial"
      | _ => if isUnsafe then "unsafe" else "safe"
    let params := ci.levelParams
    let typeClosure := QEDLeafExtract.closureOf env ci.type
    let isLocal (n : Name) : Bool := match env.getModuleIdxFor? n with
      | some idx => modules.contains env.header.moduleNames[idx.toNat]!.toString
      | none => true
    let valueCanon : Json := match ci with
      | .defnInfo d => toJson (QEDLeafExtract.canon params d.value)
      | .opaqueInfo o => toJson (QEDLeafExtract.canon params o.value)
      | _ => Json.null
    let valueSize : Nat := match ci.value? with
      | some v => QEDLeafExtract.size v
      | none => 0
    pure <| Json.mkObj [
      ("name", toJson name.toString), ("module", toJson modName),
      ("kind", toJson kind), ("type", toJson (toString ci.type)),
      ("type_canon", toJson (QEDLeafExtract.canon params ci.type)),
      ("value_canon", valueCanon),
      ("type_size", toJson (QEDLeafExtract.size ci.type)), ("value_size", toJson valueSize),
      ("levels", toJson (params.map Name.toString)),
      ("axioms", toJson (axioms.map Name.toString)),
      ("type_axioms", toJson (typeClosure.2.map Name.toString)),
      ("type_deps", toJson ((typeClosure.1.filter isLocal).map Name.toString)),
      ("implemented_by", toJson (implBy.map Name.toString)),
      ("generated", toJson (implBy.any (QEDLeafExtract.generatedCtorIdx env name ·))),
      ("unsafe_rec", toJson (partialImpl.map Name.toString)),
      ("extern", toJson isExt), ("unsafe", toJson isUnsafe),
      ("partial", toJson isPartial), ("safety", toJson safety)]
  -- a hash set: the names asked about can be many, and the environment holds millions of constants
  let wantedSet : NameSet := wanted.foldl (·.insert ·) {}
  for (name, ci) in env.constants.toList do
    let modName : String := match env.getModuleIdxFor? name with
      | some idx => env.header.moduleNames[idx.toNat]!.toString
      | none => "<current>"
    let inModule := modules.contains modName
    if inModule || wantedSet.contains name then
      rows := rows.push (← describe name ci)
    else if scanMarks then
      -- an execution boundary the export cannot show, anywhere in the environment: a short row, no axioms.
      -- The Gate tracks these declarations through the export, so it learns which targets reach them.
      let implBy := Compiler.implementedByAttr.getParam? env name
      let isExt := isExtern env name
      -- a `partial def` is an opaque constant linked to its code by *name* (`f._unsafe_rec`), with no attribute to
      -- find it by: the scan needs the convention as much as `describe` does (red team r20; the scan missed it
      -- from 2026-11-28 to 2026-11-29)
      let isPartial := match ci, implBy with
        | .opaqueInfo _, some impl => (env.find? impl).any (fun (c : ConstantInfo) => c.isUnsafe)
        | .opaqueInfo _, none => env.contains (Compiler.mkUnsafeRecName name)
        | _, _ => false
      if implBy.isSome || isExt || isPartial then
        rows := rows.push <| Json.mkObj [
          ("name", toJson name.toString), ("module", toJson modName), ("mark_only", toJson true),
          ("implemented_by", toJson (implBy.map Name.toString)), ("extern", toJson isExt),
          ("generated", toJson (implBy.any (QEDLeafExtract.generatedCtorIdx env name ·))),
          ("unsafe", toJson ci.isUnsafe), ("partial", toJson isPartial)]
  logInfo ("QED_LEAF_FACTS=" ++ (Json.arr rows).compress)

/-!
## Entry point

This file is compiled as its own module (`QEDLeafAdapterExtract`) *before* any candidate module is in
scope, so none of the code above can be affected by notation or macros a candidate declares. The driver
file then imports this module and the candidate's modules and contains only the keyword
`qed_leaf_extract`; the arguments arrive in `qedleaf-args.json` in the working directory, never as Lean
syntax that would be parsed under the candidate's notation.
-/

namespace QEDLeafExtract
open Lean

def readArgs : IO Json := do
  IO.ofExcept (Json.parse (← IO.FS.readFile "qedleaf-args.json"))

def argStrings (j : Json) (key : String) : IO (List String) :=
  IO.ofExcept (j.getObjValAs? (List String) key)

end QEDLeafExtract

syntax (name := qedLeafExtractCmd) "qed_leaf_extract" : command

open Lean Elab Command in
elab_rules : command
  | `(qed_leaf_extract) => do
    let (modules, names, scanMarks) ← liftTermElabM do
      let j ← QEDLeafExtract.readArgs
      -- `scan_marks` is optional: without it, only the listed modules and names are described
      let scan := match j.getObjValAs? Bool "scan_marks" with
        | .ok b => b
        | .error _ => false
      return (← QEDLeafExtract.argStrings j "modules", ← QEDLeafExtract.argStrings j "names", scan)
    qedLeafExtract modules names scanMarks
