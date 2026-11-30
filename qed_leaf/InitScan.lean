import Lean

/-!
QED_LEAF initializer scan.

A candidate module may declare `initialize` / `builtin_initialize` blocks. Lean runs such a block in
*every* process that imports the module through the elaborator — including the Gate's own adapter and
vacuity drivers, whose output becomes evidence. This adapter imports the candidate modules without
loading environment extensions (`importModules (loadExts := false)`), which is precisely the mode in
which no initializer executes (the `[init]` attribute's after-import hook only runs while extensions are
being finalised), and reports every declaration carrying an init attribute. The attribute parameters
themselves are ordinary imported entries and are readable in that mode.

The pipeline runs this scan before any driver imports the candidate; a non-empty report means no driver
ever does (red team r18), and the execution ledger records the boundary.

Compiled as its own module (`QEDLeafAdapterInitScan`) before any candidate code is in scope; the driver
file is `import Lean`, `import QEDLeafAdapterInitScan` and the bare keyword `qed_leaf_initscan`. The
arguments arrive in `qedleaf-args.json`, never as Lean syntax parsed under the candidate's notation.

The adapter only *reports*; it never decides anything.
-/

namespace QEDLeafInitScan
open Lean

def readArgs : IO Json := do
  IO.ofExcept (Json.parse (← IO.FS.readFile "qedleaf-args.json"))

def argStrings (j : Json) (key : String) : IO (List String) :=
  IO.ofExcept (j.getObjValAs? (List String) key)

/-- A module belongs to the candidate when it is one of the `roots` or lies under one: `Solution.Helper`
is the candidate's as much as `Solution` is (red team r24), and so is every module of a source-root tree. -/
def underRoots (roots : List String) (moduleName : String) : Bool :=
  roots.any fun r => moduleName == r || moduleName.startsWith (r ++ ".")

/-- Every declaration of the candidate's modules (see `underRoots`) that carries `[init]` or
`[builtin_init]`, with the initialising function it names (`null` for an anonymous `initialize do …`
block, which is its own `IO Unit` initialiser). `modules` are imported; `roots` classify. -/
def scan (modules : List String) (roots : List String) : IO (Array Json) := do
  let imports : Array Import := modules.toArray.map fun m => { module := m.toName }
  let env ← importModules imports {} (trustLevel := 0) (loadExts := false)
  let inModule (n : Name) : Bool := match env.getModuleIdxFor? n with
    | some idx => underRoots roots env.header.moduleNames[idx.toNat]!.toString
    | none => false
  -- `hasInitAttr` sees only *named* initialisers (`initialize foo : T ← act`); an anonymous
  -- `initialize do …` block is an `IO Unit` initialiser whose attribute parameter is anonymous and is
  -- reported by `isIOUnitInitFn` alone (measured on Lean 4.33.1: with `hasInitAttr` only, r18 scanned clean)
  let mut names : Array Name := #[]
  for (name, _) in env.constants.toList do
    if inModule name && (hasInitAttr env name || isIOUnitInitFn env name) then
      names := names.push name
  let sorted := names.qsort (·.toString < ·.toString)
  return sorted.map fun name => Json.mkObj [
    ("name", toJson name.toString),
    ("module", toJson (match env.getModuleIdxFor? name with
      | some idx => env.header.moduleNames[idx.toNat]!.toString
      | none => "<current>")),
    ("init_fn", toJson ((getInitFnNameFor? env name).map Name.toString)),
    ("io_unit", toJson (isIOUnitInitFn env name))]

end QEDLeafInitScan

syntax (name := qedLeafInitScanCmd) "qed_leaf_initscan" : command

open Lean Elab Command in
elab_rules : command
  | `(qed_leaf_initscan) => do
    let rows ← liftTermElabM do
      let j ← QEDLeafInitScan.readArgs
      let modules ← QEDLeafInitScan.argStrings j "modules"
      -- `roots` is optional: without it the imported modules themselves are the roots
      let roots := match j.getObjValAs? (List String) "roots" with
        | .ok rs => rs
        | .error _ => modules
      QEDLeafInitScan.scan modules roots
    logInfo ("QED_LEAF_INIT=" ++ (Json.arr rows).compress)
