import Lean.Data.Json
import QEDLeafPolicy.Types

/-!
# QED_LEAF policy — JSON

Parsers for the profile (only the fields the policy consults) and for the
`qedleaf-evidence/1` document. Unknown fields are ignored; missing required
fields are errors. The Gate writes both documents with sorted keys.
-/
namespace QEDLeaf
open Lean

private def getStr (j : Json) (k : String) : Except String String := do
  let v ← j.getObjVal? k
  v.getStr?

private def getBool (j : Json) (k : String) : Except String Bool := do
  let v ← j.getObjVal? k
  v.getBool?

private def getArr (j : Json) (k : String) : Except String (Array Json) := do
  let v ← j.getObjVal? k
  v.getArr?

private def getStrList (j : Json) (k : String) : Except String (List String) := do
  let arr ← getArr j k
  arr.toList.mapM (·.getStr?)

private def getOptStr (j : Json) (k : String) : Except String (Option String) :=
  match j.getObjVal? k with
  | .ok .null => .ok none
  | .ok v => v.getStr? |>.map some
  | .error _ => .ok none

def parseChecker (j : Json) : Except String Checker := do
  pure { name := ← getStr j "name", required := ← getBool j "required" }

def parseTarget (j : Json) : Except String Target := do
  let obligations ← match j.getObjVal? "obligations" with
    | .ok v => v.getArr? >>= fun a => a.toList.mapM (·.getStr?)
    | .error _ => pure []
  pure { name := ← getStr j "name", kind := ← getStr j "kind", obligations,
         witness := ← getOptStr j "witness", bound_theorem := ← getOptStr j "bound_theorem",
         relation_theorem := ← getOptStr j "relation_theorem" }

def parseAxiomPattern (j : Json) : Except String AxiomPattern := do
  pure { pattern := ← getStr j "pattern", trust := ← getStr j "trust" }

def parseProfile (j : Json) : Except String Profile := do
  let checkers ← (← getArr j "checkers").toList.mapM parseChecker
  let targets ← (← getArr j "targets").toList.mapM parseTarget
  let patterns ← match j.getObjVal? "permitted_axiom_patterns" with
    | .ok .null => pure []
    | .ok v => v.getArr? >>= fun a => a.toList.mapM parseAxiomPattern
    | .error _ => pure []
  pure { id := ← getStr j "id", digest := ← getStr j "digest", checkers,
         permitted_axioms := ← getStrList j "permitted_axioms",
         permitted_axiom_patterns := patterns,
         permitted_execution_boundaries := ← getStrList j "permitted_execution_boundaries", targets }

def parseCell (j : Json) : Except String Cell := do
  pure { checker := ← getStr j "checker", target := ← getStr j "target", state := ← getStr j "state" }

def parseObligation (j : Json) : Except String ObligationRow := do
  pure { target := ← getStr j "target", obligation := ← getStr j "obligation", satisfied := ← getBool j "satisfied" }

def parseLedgers (j : Json) : Except String (List LedgerRow) := do
  match j with
  | .obj kvs =>
    kvs.toList.mapM fun (target, v) => do
      let logical ← getStrList v "logical"
      let execution ← getStrList v "execution"
      pure { target, logical, execution : LedgerRow }
  | _ => throw "ledgers must be an object"

def parseEvidence (j : Json) : Except String Evidence := do
  let profile ← j.getObjVal? "profile"
  let matrix ← (← getArr j "matrix").toList.mapM parseCell
  let obligations ← (← getArr j "obligations").toList.mapM parseObligation
  let ledgers ← parseLedgers (← j.getObjVal? "ledgers")
  pure { schema := ← getStr j "schema",
         profile := { id := ← getStr profile "id", digest := ← getStr profile "digest" },
         toolchain_matches := ← getBool j "toolchain_matches",
         sandbox_ok := ← getBool j "sandbox_ok",
         protected_digest_matches := ← getBool j "protected_digest_matches",
         candidate_pins_match := ← getBool j "candidate_pins_match",
         export_well_formed := ← getBool j "export_well_formed",
         targets_present := ← getStrList j "targets_present",
         matrix, ledgers, obligations,
         disagreement := ← getBool j "disagreement" }

end QEDLeaf
