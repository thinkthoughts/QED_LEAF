import QEDLeafPolicy

/-!
`qedleaf-policy <profile.json> <evidence.json>`

Prints one JSON line `{"outcome": ..., "reasons": [...]}` and exits with
0 = passed, 1 = failed, 2 = inconclusive, 3 = usage/parse error (which the
Gate also treats as inconclusive).
-/
open Lean QEDLeaf

def fail (msg : String) : IO UInt32 := do
  IO.eprintln s!"qedleaf-policy: {msg}"
  IO.println (Json.compress (Json.mkObj [("outcome", "inconclusive"), ("reasons", Json.arr #[msg])]))
  return 3

def main (args : List String) : IO UInt32 := do
  match args with
  | [profilePath, evidencePath] =>
    let profileText ← IO.FS.readFile profilePath
    let evidenceText ← IO.FS.readFile evidencePath
    match Json.parse profileText, Json.parse evidenceText with
    | .ok pj, .ok ej =>
      match parseProfile pj, parseEvidence ej with
      | .ok p, .ok e =>
        let outcome := decide p e
        let rs := if outcome = .passed then [] else reasons p e
        IO.println (Json.compress (Json.mkObj [("outcome", toString outcome),
          ("reasons", Json.arr (rs.toArray.map Json.str))]))
        return match outcome with | .passed => 0 | .failed => 1 | .inconclusive => 2
      | .error err, _ => fail s!"profile: {err}"
      | _, .error err => fail s!"evidence: {err}"
    | .error err, _ => fail s!"profile JSON: {err}"
    | _, .error err => fail s!"evidence JSON: {err}"
  | _ => fail "usage: qedleaf-policy <profile.json> <evidence.json>"
