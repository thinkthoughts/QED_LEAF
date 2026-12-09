# Protocol of the confirmatory study

**Status: specified, not run.** This is the protocol the QED_LEAF paper (Bajpai and Rheinbach, *Re-checking the Lean Formalization of the Riemann Hypothesis*, December 2026) refers to
in its discussion and conclusion; it was a section of the paper's draft of 1 December 2026. Before the study is
run, the protocol, commit, profiles, datasets, primary metrics, resource budget and exclusion rules are frozen. The
paper's pilot informs feasibility, not the hypothesis test.

## 1. Research questions and falsifiable hypotheses

- **RQ1, incremental release assurance.** Does QED_LEAF prevent profile-violating acceptance beyond the Lean 4.35
  baselines? *H1*: on the preregistered evidence-integrity, execution-trust, reference-audit and reviewer attacks,
  the complete Gate has no false passes and enforces at least one requirement the configured baseline does not.
  If the baseline enforces every selected requirement, the claim is withdrawn or narrowed.
- **RQ2, policy and evidence integrity.** *H2*: systematic evidence mutations never produce passed, and the Python
  pre-check never passes when the Lean policy does not (Python = passed implies Lean = passed).
- **RQ3, fidelity advice.** *H3*: on held-out controls the advisory method reduces non-recognition relative to
  structural matching, with reported coverage, without accepting any certified separator. No superiority to BEq+
  is asserted.
- **RQ4, cost and reproducibility.** *H4*: every output replays with the pinned identities; costs and cache
  effects are measurable per stage; the acceptable cost ceiling is agreed before the run.

## 2. Baselines

All systems receive the same candidate and protected requirements where their interfaces support them; an
unsupported obligation is reported as such, not as a defect.

| ID | Configuration | Purpose |
|---|---|---|
| B0 | pinned Lean/Lake build | compilation-only acceptance |
| B1 | B0 + target-scoped axiom audit | transitive logical-trust accounting alone |
| B2 | `lake comparator` (Lean 4.35) | protected challenge and permitted axioms |
| B3 | `lake comparator --paranoid` | B2 plus the bundled independent checkers, unanimity required |
| B4 | QED_LEAF over B3 as its validation backend | the added profile, reference-audit, execution-ledger, evidence, review and attestation requirements |

The B2, B3 and B3x head-to-head on the red-team catalog has been run and is reported in the paper
(`docs/preregistration/comparator-head-to-head.md` is its registration): r05, r13 and r14 were the hypothesised
differentiators against B2 and B3, and the execution-trust fixtures added since (r18, r19, r20, r24) joined them,
each predicted before its baseline ran. The Gate's own tracks on Lean 4.33.1, 4.35.0 and 4.37.0-rc1 run in one CI
matrix. For fidelity advice: exact matching, definitional equality, the restricted method, BEq, BEq+, a fixed
syntactic metric and a frozen LLM judge where permitted, with equal budgets and lemma scope, a contingency table
of successes against BEq+, and anonymised names for the LLM judge to limit memorisation of public benchmarks.

## 3. Corpus, labels and held-out design

The initial target is 200 independently selected source statements in four strata (core logic and order,
elementary arithmetic, algebra and sets, finite combinatorial or resource-bound specifications), 50 per stratum,
10 of each for development and 40 for a locked test set; the 24 pilot theorems and their families are excluded.
Per source: at most six preregistered meaning-changing edits, four syntactic controls and two
mathematical-equivalence controls (at most 2,400 pairs; certified counts reported). The sampling unit is the
source statement. Families are grouped before partitioning; at least one held-out operator family and
independently authored controls test generalisation beyond the method's own rewrites. Reuse of miniF2F,
ProofNet# or ProofNetVerif requires a pinned port and audited labels; unpublished statements require owner
permission and are not released. Gold labels are certificates produced independently of the evaluated checker
(pointwise `forall x, P x <-> Q x`, or a separating witness), inspected by two Lean-competent reviewers with
adjudication preserved.

Order of work (counts are recruitment targets, not observations; the test set stays locked until the method and
budgets are frozen):

1. **Fix protocol and corpus split**: baselines, budgets, metrics, profiles, seeds.
2. **Development corpus**: 40 sources; tune, then freeze. **Locked test corpus**: 160 sources; held-out families
   and operators.
3. **Independent label certificates**: equivalent / separated / true-edited / uncertified / ill-typed.
4. **Paired baseline and ablation runs**: same inputs, fixed limits; unknowns, crashes and retries retained.
5. **Cluster-aware analysis and replay**: acceptance, coverage, uncertainty, cost, signed evidence.

## 4. Metrics and analysis

For certified equivalent pairs E and separated pairs N, with `y(z)` the relation a method reports for pair `z`:

```
EqRecall = #{ z in E : y(z) = equivalent } / |E|
FalseEq  = #{ z in N : y(z) = equivalent } / |N|
Coverage = #{ z : y(z) is a certificate-supported conclusive relation } / #{ well-formed pairs }
```

Certified separation, one-way implication, *unknown*, timeout, crash and unsupported cases are reported
separately; failure to prove equivalence is non-recognition, not a demonstrated difference. For release
experiments the primary metrics are profile-violating passed counts, compliant acceptance rate, explicit
rejection rate, inconclusive rate and reason fidelity; the attack catalog is finite and not a random sample, and
a zero count proves no universal property. Within each stratum, rates are averaged per source and
macro-averaged; whole source clusters are bootstrapped with a preregistered seed and 10,000 replicates, paired
for method differences; at zero-error endpoints the number of affected clusters and a cluster-level binomial
bound are reported. Per-operator analyses are exploratory.

## 5. Adversarial catalog and ablations

Each family needs an honest paired control, a frozen expected obligation and retained evidence. The fixtures
already measured are the paper's red-team catalog.

| Family | Planned cases |
|---|---|
| logical trust | direct and transitive `sorryAx`, custom axioms, native auxiliaries, cross-target permission patterns, `bv_decide` with and without a SAT certificate |
| specification drift | changed bounds, missing hypotheses, semantic-definition substitution, unconstrained holes, altered universes and built-ins, local instances and priority overrides |
| candidate execution | macros, notation hijacking, `initialize` blocks, environment edits, `debug.skipKernelTC`, subprocesses, IPC and network escape attempts, resource bombs |
| runtime boundaries | `extern`, `unsafe`, `partial`, `implemented_by`, omitted execution metadata |
| artifacts and parsing | forged dependency `.olean` files with precomputed axiom data, malformed NDJSON, oversized or cyclic references, Unicode names, namespace and path collisions, symlinks |
| evidence and caches | wrong-target results, duplicate or missing checker records, stale caches, changed profiles, checker disagreement, partial output |
| attestation and review | a valid signature by an unauthorised key, swapped subjects, stale approval, missing review, record mutation, interruption before signing |

Ablations remove one safeguard at a time (protected-reference audit, execution ledger, artifact binding,
protected-first export, required-obligation coverage, reviewer binding, independent replay) in isolated runs that
never carry release authority. A component contributes when a preregistered attack becomes accepted, or loses its
correct reason, after its removal. The two experiments use different oracles: release compliance is judged
against the profile, fidelity advice against independent certificates; an equivalent rewording can correctly fail
an exact-statement release policy while succeeding as advice.

## 6. Resources and reproduction

Untrusted inputs run only in the approved Linux isolation, without credentials or network. Limits are set before
the catalog runs. Cost measurements are repeated at least five times per project and cache condition in
randomised order, reporting median, interquartile range, peak memory, export size, retries and per-stage timing,
on core, small-Mathlib and larger multi-module projects, cold and warm. One merged commit produces all
confirmatory tables through a single reproduction entry point; at least one independent environment replays the
outputs. Frozen before execution: the hypotheses, the corpus strata and certificate criteria, the merged artifact
after checker-compatibility and containment validation, the data (public licensed statements first; owner
permission for private benchmarks; LLM inputs within agreed privacy conditions), and the compute ceiling.
Go/no-go: no known unsafe pass, reproducible policy checks, reliable gold certificates, successful containment
tests, and available baseline tools.
