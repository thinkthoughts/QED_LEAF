# QED_LEAF architecture

```
                         protected/  (read-only to candidate builds)
                         ├── index.json            profile id -> in-force digest
                         ├── profiles/*.v2.json    pinned, digested assurance profiles (patterns, dependencies, kernels)
                         └── specs/<name>/         trusted lakefile + lean-toolchain + protected modules
                                   │
 candidate/ ──────────────────────┼───────────────────────────────────────────────┐
 (untrusted .lean)                 │                                                 │
                                   ▼                                                 │
   ┌───────────────────────────  Verify Gate  (qed_leaf/gate/) ─────────────────┐   │
   │ profile.py   pinned profiles; target-scoped axiom patterns with declared    │   │
   │              trust; dependency olean digests; kernel-role checkers          │   │
   │ manifest.py  resolve+hash every binary; verify every dependency tree digest │   │
   │              against the profile; probe Lake caps; probe the sandbox        │◄──┘
   │ workspace.py fresh workspace; refuse artifacts; pins are Gate inputs;       │
   │              pinned packages linked into .lake/packages for offline builds  │
   │ runner.py    every candidate step under qedleaf-landrun (Landlock) or, for  │
   │              advisory profiles only, qedleaf-winjob (Windows job object);   │
   │              timeouts classified compute-bound / starved, starved retried   │
   │ export.py    full-node lean4export parser; canonical structural hashes;     │
   │              closures of statement and proof; two ledgers                   │
   │ pipeline.py  exports BOTH protected and candidate modules, then computes    │
   │              statement-match, definition-hole, protected-audit in-house;    │
   │              leanchecker replay; con-leche; external kernels (role: kernel: │
   │              nanoda, lean4lean, con-ron, ind-models); the lake-paranoid row │
   │              (backends/lake_paranoid.py, Lean 4.35); vacuity probe;         │
   │              pattern-aware ledger audit                                     │
   │ manifest.py  resolves lean/lake/leanchecker plus every `kind: toolchain`    │
   │              checker and exporter in the toolchain's bin (4.35 bundles      │
   │              them), standalone tools in QEDLEAF_TOOLS_DIR; all by digest    │
   │ contract.py / outcome.py   closed state vocabulary; per-checker exit tables │
   │ evidence.py  the one document the decision is a function of (+ declared    │
   │              trust, dependencies, isolation class)                          │
   │ policy.py    calls the AUTHORITATIVE Lean qedleaf-policy executable         │
   │ decide.py    Python PRE-CHECK only (never more permissive; tested vs Lean)  │
   │ certificate.py  in-toto/SLSA statement, DSSE(Ed25519), append-only log      │
   └────────────────────────────────────────────────────────────────────────────┘
                                   │  Evidence (JSON, schema-checked)
                                   ▼
   ┌──────────────  policy/  (Lean package, no deps) ───────────────┐
   │ Decide.lean     decide : Profile -> Evidence -> Outcome         │
   │                 axiomPermitted: by name, or by a pattern scoped │
   │                 to the target ({target}.<suffix>[*])            │  #print axioms: propext, Quot.sound,
   │ Theorems.lean   what `passed` implies; what forces not-passed;  │  Classical.choice (via String.toList) —
   │                 pattern-permitted axioms are target-scoped      │  no sorry, nothing non-standard
   │ Json.lean       parse Profile + Evidence                        │
   │ Main.lean       qedleaf-policy exe (exit 0/1/2)                  │
   └────────────────────────────────────────────────────────────────┘

   qed_leaf/  (analyzer: the same checkers without Lake/sandbox, for CI and local use)
   ├── worker.py    pinned toolchain (any release), dependency olean trees verified by digest,
   │                topological waves compiled in parallel, content-addressed olean/facts cache,
   │                include filter, limits from the policy, timeout provenance
   ├── Extract.lean canonical statement serialisation, type-only axiom closure, local type deps
   ├── Vacuity.lean bounded-automation vacuity probe on the elaborated statement
   ├── analyze.py   the check matrix (incl. statement-match / definition-hole / protected-audit /
   │                vacuity-probe when a protected spec is given), declared trust, timing, review hook
   ├── batch.py     N candidates × 1 policy (× 1 protected spec), shared cache, aggregate report
   ├── redteam.py   sorry / axiom / native_decide / statement-substitution arms from an honest candidate
   ├── probes.py    runs Vacuity.lean; integrations/qedsoft.py maps outcomes to PROVED/UNVERIFIED/BLOCKED
   └── proc.py      cross-platform process layer shared with the Gate runner

   qed_leaf/advisor/  (separate package; the Gate never imports it)
   ├── stale.py     STALE by digest vs a certificate (display only)
   ├── lints.py     forbidden axiom/boundary, missing obligation, import-closure-sorry (advisory)
   ├── vacuity.py   probe sources (the analyzer's probes.py runs the real driver)
   ├── mutation.py + Mutate.lean   semantic mutation of elaborated definitions, propagated through the
   │                target's local closure, classified by the kernel (killed / survived / invalid)
   └── InfoView.lean  version-pinned vscode-lean4 panel skeleton (3 rows)
```

## The invariants that matter most

1. **Only the Gate can say `passed`, and only from its own evidence.** The Advisor and any AI client live in a package the Gate does not import; `tests/test_gate_m1.py::SeparationTests` walks the import graph of `qed_leaf/gate` and fails on any advisor/AI/network import.

2. **Trust is two ledgers, never one.** Logical trust (axioms the kernel accepted) and execution trust (`implemented_by`/`extern`/`unsafe`/`partial`) are audited and reported separately, each against its own permitted list. A pattern-permitted axiom (e.g. `{target}._native.bv_decide.*`) is *declared trust*: it is admitted only for the target it is scoped to, and the certificate records the axiom, the pattern and the trust statement verbatim (`passed_axioms_named_or_scoped`, `patternMatches_scoped`).

3. **The statement is the Gate's, not the candidate's.** The protected specification is digest-pinned, exported by the Gate itself, and the candidate must restate every target (canonical structural equality of the type, `statement-match`) and every local definition the statement depends on (`definition-hole`, identical unless declared a hole). The protected statements themselves must reach no `sorry` through their types (`protected-audit`) — the gap Comparator explicitly left to the caller.

4. **Refusing is an answer.** Missing binary, wrong hash, wrong dependency digest, malformed export, timeout, OOM, crash, unsupported feature, missing sandbox, checker disagreement → `inconclusive`. A timeout carries its classification (`compute-bound` vs `starved-or-blocked`) so an honest reason survives contention.

## Outcome precedence

- Lean kernel (via leanchecker / lake replay), `statement-match`, `definition-hole`, `protected-audit`, `vacuity-probe` (a kernel-checked proof of `False` from the hypotheses), the ledger audit, `target-exists` or an obligation **rejects** → `failed`.
- An external kernel (`role: kernel`: nanoda, lean4lean, con-ron, ind-models; con-leche) or the `lake-paranoid` row rejects what the Lean kernel accepted → `inconclusive` with `disagreement=true`, reviewer escalation. A row the toolchain cannot run (no `--paranoid`, a kernel not provisioned) is `not-run`: it blocks `passed` when required, and is never a silent downgrade.
- Everything the profile requires is accepted, both ledgers within the permitted lists (names or target-scoped patterns), every obligation satisfied, no disagreement → `passed`.

## Isolation classes

| mechanism | filesystem | network | profiles |
|---|---|---|---|
| `landlock` (Linux, ABI ≥ 4) | read-only except `.lake` | TCP denied | advisory / standard / high |
| `windows-job` | unrestricted | unrestricted | advisory only |

The class actually used is recorded in every process record and in the certificate (`isolation`).

## Relationship to QEDRank

The Gate's evidence — a verdict matrix over independent checkers, two trust ledgers, a statement-integrity result, declared trust and full provenance — is exactly the input QEDRank's trust lattice ranks. The certificate schema (`qed_leaf/schema/`) is the shared contract.
