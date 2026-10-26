import QEDLeafPolicy.Types

/-!
# QED_LEAF policy — the decision

`decide` returns `passed` exactly when `passedConditions` holds (see
`Theorems.lean` for what that implies), `failed` only when the environment
preconditions held *and* an authoritative rejection is present, and
`inconclusive` otherwise.
-/
namespace QEDLeaf

def evidenceSchema : String := "qedleaf-evidence/1"

/-- Checkers whose rejection is authoritative enough to yield `failed`. Any
other required checker rejecting an otherwise accepted candidate is a
disagreement, which is `inconclusive`. The in-house statement, definition and
protected-spec checkers replaced Comparator here. -/
def authoritative : List String :=
  ["lean-build", "leanchecker", "statement-match", "definition-hole", "protected-audit", "vacuity-probe",
   "ledger-audit", "target-exists", "obligations"]

def Evidence.cell (e : Evidence) (c t : String) : String :=
  match e.matrix.find? (fun x => x.checker == c && x.target == t) with
  | some x => x.state
  | none => "not-run"

def Profile.requiredCheckers (p : Profile) : List String :=
  p.checkers.filterMap (fun c => if c.required then some c.name else none)

def Profile.targetNames (p : Profile) : List String := p.targets.map (·.name)

def profileMatches (p : Profile) (e : Evidence) : Bool :=
  e.schema == evidenceSchema && e.profile.id == p.id && e.profile.digest == p.digest

def envOk (e : Evidence) : Bool :=
  e.toolchain_matches && e.sandbox_ok && e.protected_digest_matches && e.candidate_pins_match && e.export_well_formed

def allPresent (p : Profile) (e : Evidence) : Bool :=
  p.targetNames.all (fun t => e.targets_present.contains t)

def allAccepted (p : Profile) (e : Evidence) : Bool :=
  p.targetNames.all (fun t => p.requiredCheckers.all (fun c => e.cell c t == "accepted"))

/-- The part of a pattern after `{target}.` is concretised with the target's name; a trailing `*`
matches any suffix. -/
def patternTail (target pat ax : String) : Bool :=
  let concrete := target.toList ++ pat.toList.drop "{target}".toList.length
  if concrete.getLast? == some '*' then concrete.dropLast.isPrefixOf ax.toList else ax.toList == concrete

/-- `{target}.<suffix>` with an optional trailing `*`; anything else never matches.
Mirrored exactly by `qed_leaf.model.pattern_matches`. -/
def patternMatches (target pat ax : String) : Bool :=
  if "{target}.".toList.isPrefixOf pat.toList then patternTail target pat ax else false

def axiomPermitted (p : Profile) (target ax : String) : Bool :=
  p.permitted_axioms.contains ax || p.permitted_axiom_patterns.any (fun e => patternMatches target e.pattern ax)

def ledgerRowOk (p : Profile) (l : LedgerRow) : Bool :=
  l.logical.all (fun a => axiomPermitted p l.target a) &&
  l.execution.all (fun b => p.permitted_execution_boundaries.contains b)

def ledgersOk (p : Profile) (e : Evidence) : Bool :=
  p.targetNames.all (fun t =>
    match e.ledgers.find? (fun l => l.target == t) with
    | some l => ledgerRowOk p l
    | none => false)

def obligationSatisfied (e : Evidence) (t ob : String) : Bool :=
  match e.obligations.find? (fun o => o.target == t && o.obligation == ob) with
  | some o => o.satisfied
  | none => false

def obligationsOk (p : Profile) (e : Evidence) : Bool :=
  p.targets.all (fun t => t.obligations.all (fun ob => obligationSatisfied e t.name ob))

def passedConditions (p : Profile) (e : Evidence) : Bool :=
  profileMatches p e && envOk e && allPresent p e && allAccepted p e && ledgersOk p e &&
  obligationsOk p e && !e.disagreement

def anyAuthoritativeRejection (p : Profile) (e : Evidence) : Bool :=
  p.targetNames.any (fun t => p.requiredCheckers.any (fun c => authoritative.contains c && e.cell c t == "rejected"))

def ledgerViolation (p : Profile) (e : Evidence) : Bool :=
  p.targetNames.any (fun t =>
    match e.ledgers.find? (fun l => l.target == t) with
    | some l => !ledgerRowOk p l
    | none => false)

def missingTargetAfterBuild (p : Profile) (e : Evidence) : Bool :=
  p.targetNames.any (fun t => !e.targets_present.contains t) &&
  p.targetNames.all (fun t => e.cell "lean-build" t == "accepted")

def incomplete (p : Profile) (e : Evidence) : Bool :=
  p.targetNames.any (fun t => p.requiredCheckers.any (fun c =>
    let s := e.cell c t
    s != "accepted" && s != "rejected"))

def obligationFailed (p : Profile) (e : Evidence) : Bool :=
  p.targets.any (fun t => t.obligations.any (fun ob =>
    match e.obligations.find? (fun o => o.target == t.name && o.obligation == ob) with
    | some o => !o.satisfied
    | none => false))

def failedConditions (p : Profile) (e : Evidence) : Bool :=
  profileMatches p e && envOk e &&
  (anyAuthoritativeRejection p e || ledgerViolation p e || missingTargetAfterBuild p e ||
   (obligationFailed p e && !incomplete p e))

def decide (p : Profile) (e : Evidence) : Outcome :=
  if passedConditions p e then .passed
  else if failedConditions p e then .failed
  else .inconclusive

/-- Human-readable reasons, for the certificate. Not used by `decide`. -/
def reasons (p : Profile) (e : Evidence) : List String :=
  let envReasons :=
    (if e.toolchain_matches then [] else ["toolchain does not match the profile"]) ++
    (if e.sandbox_ok then [] else ["sandbox unavailable"]) ++
    (if e.protected_digest_matches then [] else ["protected specification digest mismatch"]) ++
    (if e.candidate_pins_match then [] else ["candidate pins disagree with the profile"]) ++
    (if e.export_well_formed then [] else ["export malformed"]) ++
    (if profileMatches p e then [] else ["evidence was produced for a different profile"])
  let cellReasons := p.targetNames.flatMap (fun t => p.requiredCheckers.filterMap (fun c =>
    let s := e.cell c t
    if s == "accepted" then none else some s!"{c} on {t}: {s}"))
  let presence := p.targetNames.filterMap (fun t => if e.targets_present.contains t then none else some s!"target {t} absent from the export")
  let ledger := p.targetNames.filterMap (fun t =>
    match e.ledgers.find? (fun l => l.target == t) with
    | some l => if ledgerRowOk p l then none else some s!"trust ledger of {t} exceeds the permitted lists"
    | none => some s!"no trust ledger for {t}")
  let obligations := p.targets.flatMap (fun t => t.obligations.filterMap (fun ob =>
    if obligationSatisfied e t.name ob then none else some s!"obligation {ob} of {t.name} not satisfied"))
  let dis := if e.disagreement then ["checker disagreement recorded"] else []
  envReasons ++ cellReasons ++ presence ++ ledger ++ obligations ++ dis

end QEDLeaf
