/-!
# QED_LEAF policy — types

The decision is a pure function of a `Profile` (the subset of the pinned
assurance profile that the policy consults) and an `Evidence` document
(`qedleaf-evidence/1`, produced by the Gate). Both mirror the JSON schemas in
`qed_leaf/schema/`; `Json.lean` parses them.
-/
namespace QEDLeaf

inductive Outcome where
  | passed | failed | inconclusive
  deriving Repr, DecidableEq, Inhabited

def Outcome.toString : Outcome → String
  | .passed => "passed" | .failed => "failed" | .inconclusive => "inconclusive"

instance : ToString Outcome := ⟨Outcome.toString⟩

structure Checker where
  name : String
  required : Bool
  deriving Repr, DecidableEq, Inhabited

structure Target where
  name : String
  kind : String
  obligations : List String
  witness : Option String := none
  bound_theorem : Option String := none
  relation_theorem : Option String := none
  deriving Repr, DecidableEq, Inhabited

/-- A target-scoped axiom pattern: `{target}` stands for the target's own name
and a trailing `*` matches any suffix. Permitting one is a *declared trust*
(e.g. in the Lean compiler and the LRAT checker behind `bv_decide`), recorded
verbatim in every certificate. -/
structure AxiomPattern where
  pattern : String
  trust : String
  deriving Repr, DecidableEq, Inhabited

structure Profile where
  id : String
  digest : String
  checkers : List Checker
  permitted_axioms : List String
  permitted_axiom_patterns : List AxiomPattern := []
  permitted_execution_boundaries : List String
  targets : List Target
  deriving Repr, DecidableEq, Inhabited

structure Cell where
  checker : String
  target : String
  state : String
  deriving Repr, DecidableEq, Inhabited

structure LedgerRow where
  target : String
  logical : List String
  execution : List String
  deriving Repr, DecidableEq, Inhabited

structure ObligationRow where
  target : String
  obligation : String
  satisfied : Bool
  deriving Repr, DecidableEq, Inhabited

structure ProfileRef where
  id : String
  digest : String
  deriving Repr, DecidableEq, Inhabited

structure Evidence where
  schema : String
  profile : ProfileRef
  toolchain_matches : Bool
  sandbox_ok : Bool
  protected_digest_matches : Bool
  candidate_pins_match : Bool
  export_well_formed : Bool
  targets_present : List String
  matrix : List Cell
  ledgers : List LedgerRow
  obligations : List ObligationRow
  disagreement : Bool
  deriving Repr, DecidableEq, Inhabited

end QEDLeaf
