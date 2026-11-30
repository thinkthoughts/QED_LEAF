import Lean

/-!
QED_LEAF kernel replay, one module at a time.

`leanchecker --fresh M` replays every declaration of `M`'s import closure into one fresh environment. On the
Riemann Hypothesis development (1,379,174 declarations) that single process reached the Gate's 1.1 TB address-space
cap after 8 hours and was still growing (cluster job 14608). `leanchecker`'s other mode replays each module's own
declarations against the environment of its imports (`replayFromImports`), but it runs every module as a task of
one process: Lean maps a module's compiled file at its fixed base address once per process, so concurrent tasks
that import the same module each get a private copy, tens of gigabytes per task on that development.

This driver does what that mode does for each module, the same code (`replayFromImports` of Lean 4.37.0-rc1,
`src/lean/LeanChecker.lean`): read the module's data parts, import its imports without extensions, replay the
module's own declarations through Lean's kernel (`Lean.Kernel.Environment.replay`), and free the imports' regions.
It does so for the modules it is given one after another, so each import is mapped from the shared files rather
than copied, except a module this process replayed earlier: like `leanchecker`, the driver leaves a module's own
parts mapped (freeing them while declarations read from them may still be released would touch unmapped memory),
and a later import of it is read into a private copy. The Gate runs many such processes over the closure.

Every declaration of the closure is replayed: each module's own declarations are checked against its imports, and
every module of the closure is one of them. What this does not do is rebuild the whole environment in one
process; the export-based checkers (con-leche, nanoda, con-ron) check the closure from scratch.

Two modes, chosen by the arguments file (`$QEDLEAF_REPLAY_ARGS`, default `qedleaf-args.json`):
* `{"closure_of": [roots]}` lists the modules of the roots' import closure, dependencies first;
* `{"modules": [names]}` replays those modules and reports how many declarations each phase covered.

A failure while loading a module (a missing or unreadable file) is reported as an `error`; a failure while the kernel
replays its declarations as `rejected`. The adapter only reports; the Gate decides.

Compiled as its own module (`QEDLeafAdapterReplay`); the driver file is `import Lean`, `import QEDLeafAdapterReplay`
and the bare keyword `qed_leaf_replay`. No candidate module is imported into the elaborator: the replay loads them
as data.
-/

namespace QEDLeafReplay
open Lean

def readArgs : IO Json := do
  let file := (← IO.getEnv "QEDLEAF_REPLAY_ARGS").getD "qedleaf-args.json"
  IO.ofExcept (Json.parse (← IO.FS.readFile file))

/-- The modules of the import closure of `roots`, dependencies first, as plain (unescaped) names. -/
unsafe def closure (roots : List String) : IO (Array String) := do
  let imports : Array Import := roots.toArray.map fun m => { module := m.toName }
  let env ← importModules imports {} (trustLevel := 0) (loadExts := false)
  -- the regions stay mapped: the process ends after printing, and the names point into them (freeing first crashed:
  -- the compiler may compute a pure value after an IO action that precedes it in the source)
  return env.header.moduleNames.map (·.toString (escape := false))

/-- What `Lean.Replay` prints for a `Kernel.Exception` that is no judgement (Lean/Message.lean: `excessiveMemory`,
`deterministicTimeout`, `deepRecursion`, `interrupted`). A module whose check hit the process's `-M` limit was not
rejected; reporting it as such made a resource failure look like a refutation. -/
def resourceMarkers : List String :=
  ["(kernel) excessive memory consumption detected", "(kernel) deterministic timeout",
   "(kernel) deep recursion detected", "(kernel) interrupted"]

def isResourceFailure (msg : String) : Bool :=
  resourceMarkers.any fun marker => (msg.splitOn marker).length > 1

/-- One module's own declarations, replayed by Lean's kernel against the environment of its imports
(`replayFromImports`, Lean 4.37.0-rc1). The number of declarations replayed, or the failing phase
(`rejected`, `resource`, `error`) and why. -/
unsafe def replayModule (module : Name) : IO (Except (String × String) Nat) := do
  let loaded : Except String (Environment × Std.HashMap Name ConstantInfo) ← try
      let mFile ← findOLean module
      unless (← mFile.pathExists) do
        throw <| IO.userError s!"object file '{mFile}' of module {module} does not exist"
      -- every data part (exported, server, private)
      let mut fnames := #[mFile]
      let sFile := OLeanLevel.server.adjustFileName mFile
      if (← sFile.pathExists) then
        fnames := fnames.push sFile
        let pFile := OLeanLevel.private.adjustFileName mFile
        if (← pFile.pathExists) then
          fnames := fnames.push pFile
      let parts ← readModuleDataParts fnames
      if h : parts.size = 0 then throw <| IO.userError "failed to read module data" else
      let (mod, _) := parts[0]
      let (_, s) ← importModulesCore mod.imports |>.run
      let env ← finalizeImport s mod.imports {} 0 false false (isModule := true)
      -- the last ("most private") part subsumes the others
      let mut newConstants : Std.HashMap Name ConstantInfo := {}
      for name in parts[parts.size-1].1.constNames, ci in parts[parts.size-1].1.constants do
        newConstants := newConstants.insert name ci
      pure (.ok (env, newConstants))
    catch e => pure (.error e.toString)
  match loaded with
  | .error msg => return .error ("error", msg)
  | .ok (env, newConstants) =>
    let size := newConstants.size
    let result ← try
        discard <| env.toKernelEnv.replay newConstants
        pure (Except.ok size)
      catch e =>
        let msg := e.toString
        -- the kernel gave up rather than judged: `-M` memory, heartbeats, recursion depth, interruption
        pure (Except.error (if isResourceFailure msg then "resource" else "rejected", msg))
    -- the imports' regions, as `leanchecker` frees them; the module's own parts stay mapped (see the header)
    env.freeRegions
    return result

/-- Replay `modules` one after another. -/
unsafe def replayAll (modules : List String) : IO Json := do
  let mut checked := 0
  let mut constants := 0
  let mut rejected : Array Json := #[]
  let mut resources : Array Json := #[]
  let mut errors : Array Json := #[]
  for m in modules do
    match ← replayModule m.toName with
    | .ok n =>
      checked := checked + 1
      constants := constants + n
    | .error (phase, msg) =>
      let row := Json.mkObj [("module", toJson m), ("error", toJson (msg.take 2000).toString)]
      if phase == "rejected" then rejected := rejected.push row
      else if phase == "resource" then resources := resources.push row
      else errors := errors.push row
  return Json.mkObj [("modules", toJson modules.length), ("checked", toJson checked), ("constants", toJson constants),
                     ("rejected", Json.arr rejected), ("resources", Json.arr resources), ("errors", Json.arr errors)]

end QEDLeafReplay

syntax (name := qedLeafReplayCmd) "qed_leaf_replay" : command

open Lean Elab Command in
elab_rules : command
  | `(qed_leaf_replay) => do
    let out ← liftTermElabM do
      let j ← QEDLeafReplay.readArgs
      match j.getObjValAs? (List String) "closure_of" with
      | .ok roots => return Json.mkObj [("closure", toJson (← unsafe QEDLeafReplay.closure roots))]
      | .error _ =>
        let modules ← IO.ofExcept (j.getObjValAs? (List String) "modules")
        unsafe QEDLeafReplay.replayAll modules
    logInfo ("QED_LEAF_REPLAY=" ++ out.compress)
