import QEDLeafPolicy.Decide

/-!
# QED_LEAF policy — what `passed` means, and what it can never mean

These are the guarantees the development prompt asks for. Every statement is
about the *pure* function `decide`; the Gate's certificate carries the
`Evidence` these theorems quantify over.
-/
namespace QEDLeaf

theorem decide_passed_iff (p : Profile) (e : Evidence) :
    decide p e = .passed ↔ passedConditions p e = true := by
  unfold decide
  constructor
  · intro h
    by_cases hp : passedConditions p e = true
    · exact hp
    · simp [hp] at h
      split at h <;> simp_all
  · intro h
    simp [h]

theorem decide_failed_iff (p : Profile) (e : Evidence) :
    decide p e = .failed ↔ (passedConditions p e = false ∧ failedConditions p e = true) := by
  unfold decide
  constructor
  · intro h
    by_cases hp : passedConditions p e = true
    · simp [hp] at h
    · simp only [Bool.not_eq_true] at hp
      simp [hp] at h
      exact ⟨hp, h⟩
  · rintro ⟨hp, hf⟩
    simp [hp, hf]

/-- Unpack the conjunction behind `passed`. -/
theorem passed_conditions (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    profileMatches p e = true ∧ envOk e = true ∧ allPresent p e = true ∧ allAccepted p e = true ∧
    ledgersOk p e = true ∧ obligationsOk p e = true ∧ e.disagreement = false := by
  have hc := (decide_passed_iff p e).mp h
  unfold passedConditions at hc
  simp only [Bool.and_eq_true, Bool.not_eq_true'] at hc
  exact ⟨hc.1.1.1.1.1.1, hc.1.1.1.1.1.2, hc.1.1.1.1.2, hc.1.1.1.2, hc.1.1.2, hc.1.2, hc.2⟩

/-- 1. Every required checker accepted every target. -/
theorem passed_all_required_accepted (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    ∀ t ∈ p.targetNames, ∀ c ∈ p.requiredCheckers, e.cell c t = "accepted" := by
  have ha := (passed_conditions p e h).2.2.2.1
  unfold allAccepted at ha
  simp only [List.all_eq_true, beq_iff_eq] at ha
  exact ha

/-- 2./3. Both trust ledgers of every target are within the permitted lists: every logical
axiom is permitted for that target (by name or by a target-scoped pattern) and every execution
boundary is in the permitted list. -/
theorem passed_ledgers_permitted (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    ∀ t ∈ p.targetNames, ∃ l ∈ e.ledgers, l.target = t ∧
      (∀ a ∈ l.logical, axiomPermitted p l.target a = true) ∧
      (∀ b ∈ l.execution, b ∈ p.permitted_execution_boundaries) := by
  have hl := (passed_conditions p e h).2.2.2.2.1
  unfold ledgersOk at hl
  simp only [List.all_eq_true] at hl
  intro t ht
  have := hl t ht
  split at this
  · rename_i l hfind
    refine ⟨l, List.mem_of_find?_eq_some hfind, ?_, ?_, ?_⟩
    · have := List.find?_some hfind
      simpa [beq_iff_eq] using this
    · unfold ledgerRowOk at this
      simp only [Bool.and_eq_true, List.all_eq_true, List.contains_iff_mem] at this
      exact this.1
    · unfold ledgerRowOk at this
      simp only [Bool.and_eq_true, List.all_eq_true, List.contains_iff_mem] at this
      exact this.2
  · simp at this

/-- 2'. Unpacking `axiomPermitted`: every axiom in a passed target's logical ledger is either
named in `permitted_axioms` or matched by a pattern scoped to that very target. -/
theorem passed_axioms_named_or_scoped (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    ∀ t ∈ p.targetNames, ∃ l ∈ e.ledgers, l.target = t ∧
      ∀ a ∈ l.logical, a ∈ p.permitted_axioms ∨
        ∃ pat ∈ p.permitted_axiom_patterns, patternMatches l.target pat.pattern a = true := by
  intro t ht
  obtain ⟨l, hl, hlt, hax, _⟩ := passed_ledgers_permitted p e h t ht
  refine ⟨l, hl, hlt, ?_⟩
  intro a ha
  have := hax a ha
  unfold axiomPermitted at this
  simp only [Bool.or_eq_true, List.contains_iff_mem, List.any_eq_true] at this
  exact this

/-- A pattern that is not target-scoped (no `{target}.` prefix) never matches anything, so every
pattern-permitted axiom was admitted by a rule the profile tied to a specific target. -/
theorem patternMatches_scoped (target pat ax : String)
    (h : patternMatches target pat ax = true) : "{target}.".toList.isPrefixOf pat.toList = true := by
  unfold patternMatches at h
  split at h
  · assumption
  · exact absurd h Bool.false_ne_true

/-- 4. If `statement-match` is a required checker it accepted every target: the candidate
states exactly the protected specification's proposition. -/
theorem passed_statement_match_ok (p : Profile) (e : Evidence) (h : decide p e = .passed)
    (hc : "statement-match" ∈ p.requiredCheckers) :
    ∀ t ∈ p.targetNames, e.cell "statement-match" t = "accepted" :=
  fun t ht => passed_all_required_accepted p e h t ht "statement-match" hc

/-- 5./6. The toolchain matched, the sandbox was in force, the protected spec
and candidate pins matched, and the export was well formed. -/
theorem passed_environment (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    e.toolchain_matches = true ∧ e.sandbox_ok = true ∧ e.protected_digest_matches = true ∧
    e.candidate_pins_match = true ∧ e.export_well_formed = true := by
  have he := (passed_conditions p e h).2.1
  unfold envOk at he
  simp only [Bool.and_eq_true] at he
  exact ⟨he.1.1.1.1, he.1.1.1.2, he.1.1.2, he.1.2, he.2⟩

/-- 7. Every required target exists in the Gate-produced export. -/
theorem passed_targets_present (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    ∀ t ∈ p.targetNames, t ∈ e.targets_present := by
  have hp := (passed_conditions p e h).2.2.1
  unfold allPresent at hp
  simp only [List.all_eq_true, List.contains_iff_mem] at hp
  exact hp

/-- 8. Every obligation of every target is recorded as satisfied. -/
theorem passed_obligations (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    ∀ t ∈ p.targets, ∀ ob ∈ t.obligations, obligationSatisfied e t.name ob = true := by
  have ho := (passed_conditions p e h).2.2.2.2.2.1
  unfold obligationsOk at ho
  simp only [List.all_eq_true] at ho
  exact ho

/-- The evidence was produced for exactly this profile (id and digest). -/
theorem passed_profile_matches (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    e.profile.id = p.id ∧ e.profile.digest = p.digest := by
  have hm := (passed_conditions p e h).1
  unfold profileMatches at hm
  simp only [Bool.and_eq_true, beq_iff_eq] at hm
  exact ⟨hm.1.2, hm.2⟩

/-- No checker disagreement was recorded. -/
theorem passed_no_disagreement (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    e.disagreement = false :=
  (passed_conditions p e h).2.2.2.2.2.2

/-- Any missing, not-run, unsupported, timeout, OOM or crash cell of a required
checker on a required target rules out `passed`. -/
theorem not_passed_of_non_accepted (p : Profile) (e : Evidence) (t c : String)
    (ht : t ∈ p.targetNames) (hc : c ∈ p.requiredCheckers) (hs : e.cell c t ≠ "accepted") :
    decide p e ≠ .passed := by
  intro h
  exact hs (passed_all_required_accepted p e h t ht c hc)

theorem not_passed_of_incomplete (p : Profile) (e : Evidence) (h : incomplete p e = true) :
    decide p e ≠ .passed := by
  unfold incomplete at h
  simp only [List.any_eq_true, Bool.and_eq_true, bne_iff_ne, ne_eq] at h
  obtain ⟨t, ht, c, hc, hne, _⟩ := h
  exact not_passed_of_non_accepted p e t c ht hc hne

theorem not_passed_of_bad_toolchain (p : Profile) (e : Evidence) (h : e.toolchain_matches = false) :
    decide p e ≠ .passed := by
  intro hp
  have := (passed_environment p e hp).1
  simp [h] at this

theorem not_passed_of_no_sandbox (p : Profile) (e : Evidence) (h : e.sandbox_ok = false) :
    decide p e ≠ .passed := by
  intro hp
  have := (passed_environment p e hp).2.1
  simp [h] at this

theorem not_passed_of_malformed_export (p : Profile) (e : Evidence) (h : e.export_well_formed = false) :
    decide p e ≠ .passed := by
  intro hp
  have := (passed_environment p e hp).2.2.2.2
  simp [h] at this

theorem not_passed_of_disagreement (p : Profile) (e : Evidence) (h : e.disagreement = true) :
    decide p e ≠ .passed := by
  intro hp
  have := passed_no_disagreement p e hp
  simp [h] at this

/-- `failed` is only ever produced with the environment preconditions in force. -/
theorem failed_environment (p : Profile) (e : Evidence) (h : decide p e = .failed) :
    envOk e = true ∧ profileMatches p e = true := by
  have hf := ((decide_failed_iff p e).mp h).2
  unfold failedConditions at hf
  simp only [Bool.and_eq_true] at hf
  exact ⟨hf.1.2, hf.1.1⟩

end QEDLeaf
