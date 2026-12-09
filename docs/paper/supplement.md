# Supplement to the QED_LEAF paper

Material the paper (Bajpai and Rheinbach, *Re-checking the Lean Formalization of the Riemann Hypothesis*, December 2026) refers to and does not print. Everything here was measured;
the paper's provenance appendix names the commit or CI run for each item.

## 1. Policy types and theorem statements

The policy's types (`policy/QEDLeafPolicy/Types.lean`, abbreviated; several fields of one type are written on one
line):

```lean
inductive Outcome where | passed | failed | inconclusive

structure Checker where  name : String;  required : Bool
structure Target where
  name kind : String                       -- kind: "theorem" | "definition"
  obligations : List String                -- nonvacuous | complexity | refinement | runtime
  witness bound_theorem relation_theorem : Option String := none
structure AxiomPattern where
  pattern : String                         -- "{target}.<suffix>[*]"
  trust : String                           -- the declared trust, verbatim in every certificate
structure Profile where
  id digest : String
  checkers : List Checker
  permitted_axioms : List String
  permitted_axiom_patterns : List AxiomPattern := []
  permitted_execution_boundaries : List String
  targets : List Target

structure Cell where  checker target state : String      -- state: accepted | rejected | ...
structure LedgerRow where  target : String;  logical execution : List String
structure ObligationRow where  target obligation : String;  satisfied : Bool
structure Evidence where
  schema : String
  profile : ProfileRef                     -- id and digest the evidence was produced for
  toolchain_matches sandbox_ok protected_digest_matches
    candidate_pins_match export_well_formed : Bool
  targets_present : List String
  matrix : List Cell                       -- one cell per (checker, target)
  ledgers : List LedgerRow
  obligations : List ObligationRow
  disagreement : Bool
```

Statements of the master characterisation and three consequences (`policy/QEDLeafPolicy/Theorems.lean`; Unicode
quantifiers and connectives written in ASCII):

```lean
theorem decide_passed_iff (p : Profile) (e : Evidence) :
    decide p e = .passed <-> passedConditions p e = true

theorem passed_conditions (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    profileMatches p e = true /\ envOk e = true /\ allPresent p e = true /\
    allAccepted p e = true /\ ledgersOk p e = true /\ obligationsOk p e = true /\
    e.disagreement = false

theorem passed_axioms_named_or_scoped (p : Profile) (e : Evidence) (h : decide p e = .passed) :
    forall t in p.targetNames, exists l in e.ledgers, l.target = t /\
      forall a in l.logical, a in p.permitted_axioms \/
        exists pat in p.permitted_axiom_patterns, patternMatches l.target pat.pattern a = true

theorem failed_environment (p : Profile) (e : Evidence) (h : decide p e = .failed) :
    envOk e = true /\ profileMatches p e = true
```

## 2. Targeted checks and probes

Live experiments in which each check was given exactly the failure it targets (Windows 11, Lean 4.33.1, measured
on 2026-09-21; report `docs/milestones/M9.md`). Probe outcomes are advice.

| Experiment | Outcome |
|---|---|
| weakened statement (… ∨ `True`) | fails `statement-match` only |
| a protected definition changed | fails `definition-hole`, naming that definition |
| specification built on `def f := sorry` | fails `protected-audit` with `sorryAx` in the type's axioms, while `statement-match` passes |
| tampered dependency digest; dependency absent | inconclusive (digest mismatch); inconclusive (build failed) |
| semantic mutation of two certificate bounds | “× 2” of an upper bound killed, “+1” survived; threshold “→ 0” killed, “× 2” survived; an unreferenced definition reported unrelated; survival alone proves nothing |
| vacuity: n<3∧ n>5 | *contradictory*, reviewer required |
| vacuity: n<3∧ 0<n⊢ n<10 | 0<n not load-bearing in that proof |
| Windows job object | a 128 MiB job kills a 400 MiB allocation; a leaked variable does not reach the child; a wall-clock kill takes the tree in under 8 s; no filesystem or network containment |

## 3. Statement-comparison pilot

The benchmark derives 279 well-formed variants from 24 proved theorems in core Lean: 183 mutants (93 refuted by
Lean, 56 proved true, 34 undetermined) and 96 controls, with no ill-typed variant discarded. Stored rows and
scores: `examples/fidelity-bench/results/`.

Comparison methods on the 279 variants. Brackets: 95% theorem-level bootstrap intervals. *By soundness*: the rate
cannot be otherwise. *No theorem* / *every theorem*: a boundary rate, with the exact 95% interval for the share
of the 24 theorems affected.

| Method | Verified mistranslations not accepted as equivalent | All mutants not recognised as equivalent | Controls not recognised (false alarms) |
|---|---|---|---|
| exact match (structural) | 93/93, by soundness | 183/183; every theorem [85.8, 100] | 96/96; every theorem [85.8, 100] |
| definitional (`isDefEq`) | 93/93, by soundness | 183/183; every theorem [85.8, 100] | 57/96, 59.4% [52.8, 66.3] |
| restricted equivalence (QED_LEAF) | 93/93, by soundness | 183/183; every theorem [85.8, 100] | 0/96; no theorem [0, 14.2] |
| vacuity findings | 0/93; no theorem [0, 14.2] | 6/183, 3.3% [0.5, 6.8] | 0/96; no theorem [0, 14.2] |

Abstention and coverage on the same variants (intervals as above).

| Quantity | rate |
|---|---|
| ground truth decided: mutant refuted or proved by Lean | 149/183, 81.4% [72.0, 88.7] |
| restricted equivalence answers *unknown* on a rewording | 0/96; no theorem [0, 14.2] |
| restricted equivalence gives a direction (one implication) on a mutant | 35/183, 19.1% [12.9, 26.2] |
| restricted equivalence gives a direction on a verified mistranslation | 26/93, 28.0% [20.0, 36.8] |

**What the pilot supports.** The restricted method recognises all 96 controls, against 39 for definitional equality and none for exact matching, and accepts none of the 93 refuted variants—the latter by soundness, so the informative numbers are the false-alarm rate and the abstention. None of the 56 true mutants was called equivalent, a search observation rather than a certificate of difference. All 24 dropped-hypothesis variants received the one-way label *stronger*, read as a certified candidate-to-reference implication, not as strictness. The six vacuity findings are contradictory-premise mutants, which refutation can never expose because such a statement is true.

**Threats to validity.** The theorems are small and in core Lean; the operators and the control rewrites were chosen by us, so the 0/96 false-alarm rate may be tuned to the controls; 34 of 183 mutants have no ground truth; with 24 theorems the intervals are wide, and at the boundary they bound the share of theorems affected, not the per-variant rate: the 0/96 result rules out a method that fails on more than about one theorem in seven, no more.

### Per operator

Ground truth for mutants (refuted / proved / undetermined), alarms raised by each method (structural /
definitional / equivalence / vacuity), and the relation the restricted method reported (equivalent / stronger /
weaker / unknown; directional labels are one-way implication evidence).

| Operator | Kind | n | Ref./proved/undet. | Alarms S/D/E/V | Relation eq/str/weak/unk |
|---|---|---|---|---|---|
| < sides swapped | mutant | 16 | 10 / 4 / 2 | 16 / 16 / 16 / 3 | 0 / 0 / 0 / 16 |
| < → ≤ | mutant | 16 | 6 / 7 / 3 | 16 / 16 / 16 / 0 | 0 / 1 / 0 / 15 |
| = → ≠ | mutant | 11 | 9 / 0 / 2 | 11 / 11 / 11 / 0 | 0 / 0 / 0 / 11 |
| hypothesis dropped | mutant | 24 | 23 / 1 / 0 | 24 / 24 / 24 / 0 | 0 / 24 / 0 / 0 |
| numeral +1 | mutant | 23 | 8 / 9 / 6 | 23 / 23 / 23 / 0 | 0 / 3 / 1 / 19 |
| numeral -1 | mutant | 16 | 5 / 8 / 3 | 16 / 16 / 16 / 0 | 0 / 1 / 3 / 12 |
| ∀ → ∃ | mutant | 24 | 0 / 8 / 16 | 24 / 24 / 24 / 0 | 0 / 0 / 0 / 24 |
| ∃ → ∀ | mutant | 3 | 3 / 0 / 0 | 3 / 3 / 3 / 0 | 0 / 0 / 0 / 3 |
| ∧ → ∨ | mutant | 4 | 0 / 3 / 1 | 4 / 4 / 4 / 0 | 0 / 0 / 0 / 4 |
| ∨ → ∧ | mutant | 2 | 2 / 0 / 0 | 2 / 2 / 2 / 0 | 0 / 0 / 0 / 2 |
| ≠ → = | mutant | 2 | 2 / 0 / 0 | 2 / 2 / 2 / 0 | 0 / 0 / 0 / 2 |
| ≤ sides swapped | mutant | 21 | 20 / 1 / 0 | 21 / 21 / 21 / 0 | 0 / 2 / 0 / 19 |
| ≤ → < | mutant | 21 | 5 / 15 / 1 | 21 / 21 / 21 / 3 | 0 / 0 / 0 / 21 |
| < written as > | control | 16 | — | 16 / 0 / 0 / 0 | 16 / 0 / 0 / 0 |
| = sides swapped | control | 11 | — | 11 / 11 / 0 / 0 | 11 / 0 / 0 / 0 |
| double negation | control | 24 | — | 24 / 24 / 0 / 0 | 24 / 0 / 0 / 0 |
| hypotheses curried | control | 8 | — | 8 / 8 / 0 / 0 | 8 / 0 / 0 / 0 |
| hypotheses reordered | control | 8 | — | 8 / 8 / 0 / 0 | 8 / 0 / 0 / 0 |
| ∧ commuted | control | 4 | — | 4 / 4 / 0 / 0 | 4 / 0 / 0 / 0 |
| ∨ commuted | control | 2 | — | 2 / 2 / 0 / 0 | 2 / 0 / 0 / 0 |
| ≠ written as ¬ = | control | 2 | — | 2 / 0 / 0 / 0 | 2 / 0 / 0 / 0 |
| ≤ written as ≥ | control | 21 | — | 21 / 0 / 0 / 0 | 21 / 0 / 0 / 0 |

### Naive intervals, for the record

The first report used variant-level Clopper-Pearson intervals: definitional false alarms 48.9-69.3%,
restricted-equivalence false alarms 0-3.8%, vacuity findings 1.2-7.0%. Correlated variants of 24 theorems are not
279 independent samples; these intervals are kept in `fidelity.json` as `ci95_naive` and are descriptive only.

## 4. A concrete profile and evidence record

The pinned pilot profile with digests shortened (`protected/profiles/lean-4.33.1-standalone.v2.json`,
abbreviated):

```json
{ "schema": "qedleaf-profile/1", "id": "lean-4.33.1-standalone", "version": 2,
  "digest": "702fe293...", "assurance_level": "standard",
  "toolchain": { "name": "leanprover/lean4:v4.33.1", "lean_githash": "819816b2..." },
  "exporter": { "executable": "lean4export", "format_version": "3.1.0",
                "source": { "commit": "15f6055e..." } },
  "checkers": [ { "name": "lean-build",      "required": true, "kind": "toolchain",
                  "exit_codes": { "0": "accepted", "1": "rejected" } },
                { "name": "leanchecker",     "required": true, "kind": "toolchain", "args": ["--fresh"],
                  "exit_codes": { "0": "accepted", "1": "rejected" } },
                { "name": "statement-match", "required": true, "kind": "internal", ... },
                { "name": "definition-hole", ... }, { "name": "protected-audit", ... },
                { "name": "ledger-audit", ... },    { "name": "target-exists", ... } ],
  "binaries": { "lean": { "sha256": "e8baaa71..." }, "lake": { "sha256": "60330ab6..." },
                "leanchecker": { "sha256": "84bc3e7c..." }, "lean4export": { "sha256": "805ab4cc..." } },
  "sandbox": { "required": true, "mechanism": "landlock", "launcher": "qedleaf-landrun",
               "min_abi": 4, "network": "deny" },
  "permitted_axioms": ["propext", "Quot.sound", "Classical.choice"],
  "permitted_execution_boundaries": [], "permitted_axiom_patterns": [],
  "protected": { "spec": "pilot", "modules": ["Challenge"], "digest": "c2d54b34...",
                 "files": { "Challenge.lean": "8acbaa58...", "lakefile.toml": "69466c0b...",
                            "lean-toolchain": "3aac669c...", "lake-manifest.json": "81399a08..." } },
  "candidate": { "modules": ["Solution"] },
  "targets": [ { "name": "pilot_add_zero", "kind": "theorem",
                 "obligations": ["nonvacuous"], "witness": "pilot_add_zero_witness" },
               { "name": "pilot_add_zero_witness", "kind": "theorem", "obligations": [] } ],
  "limits": { "wall_seconds": 600, "memory_mb": 4096, "max_files": 100,
              "max_source_bytes": 2097152, "output_bytes": 16777216 },
  "signing": { "required": false, "algorithm": "ed25519" } }
```

The evidence the Gate wrote for the honest pilot candidate under it, reduced to the fields the policy consults
(the full record also carries artifact digests, declared trust, dependencies, isolation class, every process
record and resources):

```json
{ "schema": "qedleaf-evidence/1",
  "profile": { "id": "lean-4.33.1-standalone", "digest": "702fe293..." },
  "toolchain_matches": true, "sandbox_ok": true, "protected_digest_matches": true,
  "candidate_pins_match": true, "export_well_formed": true, "export_format_version": "3.1.0",
  "targets_present": ["pilot_add_zero", "pilot_add_zero_witness"],
  "matrix": [ { "checker": "lean-build",      "target": "pilot_add_zero", "state": "accepted" },
              { "checker": "leanchecker",     "target": "pilot_add_zero", "state": "accepted" },
              { "checker": "statement-match", "target": "pilot_add_zero", "state": "accepted" },
              ... one cell per (checker, target) ... ],
  "ledgers": { "pilot_add_zero":         { "logical": [], "execution": [] },
               "pilot_add_zero_witness": { "logical": [], "execution": [] } },
  "obligations": [ { "target": "pilot_add_zero", "obligation": "nonvacuous",
                     "satisfied": true, "detail": "witness pilot_add_zero_witness accepted by all required checkers" } ],
  "disagreement": false, "isolation": "landlock" }
```
