# QED_LEAF

<img src="docs/logo.png" alt="QED_LEAF" width="316">

QED_LEAF is a reproducible assurance-and-release system for Lean 4 proofs. It answers a narrow, important question — *may this development be released under this exact assurance profile?* — and answers it **fail-closed**: `passed`, `failed`, or `inconclusive`, where only a pinned pipeline (Lean + independent checkers + a formalized policy) can ever produce `passed`.

It is built as three strictly separated layers:

```
Lean 4 + InfoView     → live proof goals, diagnostics, normal completion
QED_LEAF Advisor      → lints, explanations, vacuity/mutation probes, code actions
QED_LEAF Verify Gate  → immutable, signed release decision: passed / failed / inconclusive
```

Nothing an editor, an AI suggestion, a tactic completion or a linter produces can make a proof `passed`. Only the Gate can, and only when its own evidence — produced by building the candidate itself, in a sandbox, from a pinned toolchain — satisfies a policy that is written and proved in Lean.

## What "compiles" does not mean

A Lean file that builds cleanly can still prove nothing. Four ways, all of which QED_LEAF rejects and names:

| cheat | builds? | caught by |
|---|---|---|
| `sorry` / `admit` | yes (warning) | `sorry-free` — the kernel-level `sorryAx` in the axiom closure |
| `axiom foo : <goal>` | yes | `axiom-policy` — allow-list, never a deny-list |
| `native_decide`, or a `bv_decide` that reached the SAT solver | yes | `axiom-policy` — the per-declaration `<name>._native.*` axiom |
| a weaker statement under the same name | yes | `statement-match` — canonical structural equality against a *protected* specification the candidate cannot edit |

`qed-leaf redteam` derives all four from an honest candidate and runs them; the matrix must discriminate every arm.

## The Gate

`qed-leaf verify --profile <id> --protected <dir> --candidate <dir>` runs, in order:

1. resolve the profile and verify its digest against the protected index;
2. verify the tool manifest — Lean/Lake versions and git hash, the SHA-256 of every pinned binary, the digest of every pinned dependency's olean tree, the probed Lake capabilities, and the sandbox;
3. snapshot the candidate, refusing build artifacts and treating a candidate `lean-toolchain`/`lake-manifest`/`lakefile` as a **pin mismatch** (pins are Gate inputs, never candidate inputs). The candidate is its modules' trees (`Main.lean`, `Main/…`) plus any `candidate.source_roots` the profile admits: top-level trees without a root file of their own (`Development/…`), for developments laid out that way;
4. snapshot the protected specification and check its digest against the profile;
5. build the protected spec, then the candidate, in the sandbox with no network and the profile's CPU/memory/time limits (pinned dependency packages are linked into the workspace, never fetched);
6. export **both** the protected and the candidate module with the pinned exporter; hash and parse both;
7. compute, from the two exports, `statement-match` (every target restates exactly the protected proposition), `definition-hole` (every local definition a statement depends on is restated identically, or, for a declared hole, with the same kind/type/universes/safety) and `protected-audit` (the protected statements themselves reach no `sorry` or forbidden axiom through their types);
8. run the remaining checkers: `leanchecker --fresh` replay, con-leche when configured, every external kernel the profile lists (`role: kernel` — nanoda, lean4lean, con-ron, the toolchain's leanchecker-paranoid, and lean-inductive-models for the inductive types), the toolchain's own `lake comparator --paranoid` when the profile lists it as a row (`lake-paranoid`, Lean 4.35), and the vacuity probe when configured;
9. audit two separate trust ledgers from the Gate-produced export and a Lean adapter — **logical** (`sorryAx`, custom axioms, `Lean.trustCompiler`, the three standard axioms) and **execution** (`implemented_by`, `extern`, `unsafe`, `partial`) — permitting an axiom either by name or by a *target-scoped pattern*, and recording every pattern-permitted axiom as declared trust;
10. evaluate the profile's obligations (`nonvacuous`, `complexity`, `refinement`, `runtime`);
11. decide with the authoritative Lean policy executable (`qedleaf-policy`);
12. emit a content-addressed, optionally DSSE-signed certificate.

Fail-closed means: a missing binary, wrong hash, wrong dependency digest, malformed export, timeout, OOM, crash, unsupported checker feature, stale artifact, missing sandbox, or checker **disagreement** is `inconclusive`; `failed` is reserved for an explicit rejection by the Lean kernel, an in-house statement check, a required checker, or the trust-ledger audit. An external kernel rejecting something the Lean kernel accepted is a recorded disagreement (inconclusive), never a pass. A timeout is classified `compute-bound` or `starved-or-blocked` from the CPU time the child actually got, and a starved one is retried once, so the recorded reason is honest under load.

Comparator is no longer a dependency: its statement match, axiom check and kernel replay are the in-house steps 7–9 above, and the one gap its README left to the caller — trusting the challenge's import closure — is closed by `protected-audit`.

## The policy is Lean, and it is proved

`policy/` is a Lean package. `QEDLeaf.decide : Profile → Evidence → Outcome` is the release decision, and `QEDLeafPolicy/Theorems.lean` proves what `passed` implies: every required checker accepted every target; every logical axiom of every target is permitted *for that target* — by name, or by a pattern scoped to it (`passed_axioms_named_or_scoped`; a pattern that is not target-scoped never matches, `patternMatches_scoped`); every execution boundary is permitted; the toolchain, sandbox, protected digest, candidate pins and export all held; every target is present; every obligation is satisfied; the evidence is for this profile's digest; and no disagreement was recorded. It also proves that any non-accepted cell, bad toolchain, missing sandbox, malformed export or disagreement forces `≠ passed`, and that `failed` is only produced with the environment preconditions in force. `#print axioms` shows the proofs use only the three standard axioms — `propext`, `Quot.sound`, and `Classical.choice`, the last reaching them through `String.toList` in Lean 4.33.1's string implementation; there is no `sorry` and nothing non-standard, and CI refuses anything else. The Gate calls the compiled `qedleaf-policy` executable and records its digest in the certificate; the Python code contains only a pre-check that is proved (by test, against the real executable, including pattern-permitted axioms) never to be more permissive than Lean.

## Certificates

Each result is an in-toto Statement with a SLSA v1 provenance predicate: the `subject` lists the digests of the candidate source, import closure, protected spec, every `.olean`, every export and the evidence; `resolvedDependencies` lists the toolchain, every pinned binary and every pinned dependency package by digest. The statement carries the declared trust (every pattern-permitted axiom with its pattern and trust statement), the isolation class actually used (`landlock` / `windows-job` / `none`), the verdict matrix and both ledgers. Certificates are content-addressed and appended to a log; `qed-leaf cert verify` re-checks content-address integrity, the DSSE (Ed25519) signature, and that the subjects still describe the embedded evidence, so any tampering is caught. An unsigned certificate is `unsigned-local` and can never be a high-assurance `passed`.

## The sandbox

Candidate code executes arbitrary Lean at elaboration time, so it always runs under a launcher that applies its limits before the child executes: `qedleaf-landrun` (Landlock: read-only filesystem except the workspace's `.lake`, TCP bind/connect denied, abstract sockets and signals scoped, the environment emptied except an allow-list, `PR_SET_NO_NEW_PRIVS`) on Linux, or `qedleaf-winjob` (a Windows job object: per-process and per-job memory limits, a CPU-time limit, kill-on-close, UI restrictions, a scrubbed environment — but an *unrestricted* filesystem and network). A profile may select `windows-job` only at the `advisory` assurance level, and every certificate records which class was used. Both launchers refuse to run unsandboxed; when the mechanism is unavailable the run is `inconclusive`, never a silent unsandboxed execution.

## The analyzer

The same checkers without Lake or a sandbox, for CI and local use on any platform:

```
qed-leaf analyze  --source <dir> --policy <policy.json> [--protected <dir>] --output .qed-leaf --local-trust
qed-leaf batch    --candidates <dir-of-dirs> --policy ... [--protected ...]     # shared cache, aggregate report, fail-closed exit
qed-leaf redteam  --source <honest-dir> --policy ... [--protected ...]           # sorry / axiom / native_decide / substitution arms
qed-leaf adapt qedsoft --source ... --policy ...  |  --report <report.json>     # PROVED / UNVERIFIED / BLOCKED
qed-leaf review   --report <report.json> --reviewer <id> --decision match|mismatch
qed-leaf mutate   --source ... --policy ... [--definitions ...]                  # semantic mutation (advisory)
qed-leaf equiv    --source ... --policy ... --pair CANDIDATE=GOLD                # statement equivalence (advisory)
qed-leaf fidelity-bench --source ... --policy ... [--targets ...]                # mistranslation benchmark (advisory)
qed-leaf vscode init [<lean-project>]                                            # VS Code tasks + local policy, deps pinned
qed-leaf deps pin [--project <dir>]                                              # re-pin Lake build trees after lake build
```

`analyze --all-theorems` makes every user-written theorem of the snapshot a target (the policy's `targets` may then be empty); `--format diagnostics` prints `file:line:col: severity: message` lines — one per theorem that did not pass, with the reason, plus each place Lean reports a `sorry` — which editors and CI annotators pick up directly.

A schema-2 policy pins any Lean release (`toolchain`), declares dependency olean trees by digest (verified before they reach `LEAN_PATH`), permits axioms by name or by target-scoped pattern with a stated trust, sets its own limits and include filter, and lists the definitions that may be holes. Modules compile in topological waves in parallel and are reused from a content-addressed cache keyed on the exact Lean binary, the dependency digests and the sources; a fully cached re-run spawns no Lean process at all. Every report carries `timing` (per step, with CPU seconds and timeout classification) and `metrics` (statement and proof sizes, axiom counts), and `mathematical_fidelity` stays `review-pending` until a human records a decision with `qed-leaf review` — formal verification never establishes that the statement captures the intended mathematics.

## The Advisor

`qed-leaf advise`, `qed-leaf mutate` and the `qed_leaf/advisor/` package produce lints (forbidden axiom/boundary, missing obligation, `import-closure-sorry`: a `sorry`-ed declaration in an imported module acts as an axiom for anything that uses it), STALE detection (a release result goes stale by digest the moment its import closure changes), vacuity probes (derive `False` from a target's hypotheses, or clear each hypothesis and re-prove, with real Lean tactics on the elaborated statement) and **semantic mutation** of candidate definitions: `Mutate.lean` mutates the *elaborated* value (re-synthesising instances), propagates the mutant through every local definition the target depends on, and asks the kernel whether the original proof still type-checks — `survived` is a weak-specification finding. Every advisory output is a **draft**: valid only once Lean elaborates it, release-approved only after the whole Gate passes. The Gate package never imports the Advisor (enforced by an import-graph test), so no suggestion can leak into a verdict.

## Statement fidelity

`statement-match` is exact: a correct formalisation worded differently fails it. Two advisory tools
close that gap and measure it (`qed_leaf/advisor/Fidelity.lean`, `fidelity.py`):

* **`qed-leaf equiv`** relates a candidate statement to a gold one: `identical`, `definitional`
  (`isDefEq`), `equivalent` (kernel-checked proofs of both implications), `stronger` (candidate ⇒
  gold only), `weaker` (gold ⇒ candidate only) or `unknown`, plus the vacuity probe on the
  candidate. The implications are attempted with logic-level steps only — `exact`,
  `apply … <;> assumption`, constructors, and `simp only` with order, negation, commutation and
  currying lemmas — and a proof counts only if it uses the hypothesis. Arithmetic automation is
  excluded on purpose: any two *true* closed statements are logically equivalent, so a prover allowed
  to use arithmetic would "show" unrelated theorems equivalent.
* **`qed-leaf fidelity-bench`** turns proved theorems into a labelled benchmark. It derives
  *mutants* that change the claim (hypothesis dropped, `≤`→`<`, sides swapped, `=`→`≠`, `∧`→`∨`,
  `∃`→`∀`, `∀`→`∃`, a numeral ±1) and *controls* that only reword it (`≤` as `≥`, `≠` as `¬ =`,
  `=` sides swapped, `∧`/`∨` commuted, hypotheses reordered or curried, double negation), runs
  `structural`, `definitional`, `equivalence` and `vacuity` on every variant, and reports detection
  and false-alarm rates with theorem-level bootstrap intervals (the variants of one theorem are not
  independent trials), plus abstention and coverage, overall and per operator
  (`fidelity.json`, `fidelity.md`, `fidelity-tables.tex`). Ground truth is sound: controls are
  equivalent by construction, and a mutant is a *verified* mistranslation when Lean refutes it (a
  kernel-checked negation, or a counterexample found by `decide` on small values) — the gold statement
  is a theorem, so a false variant cannot be equivalent to it.

On the 24 theorems of `examples/fidelity-bench` (279 variants; [results](examples/fidelity-bench/results/fidelity.md)),
exact matching flags all 96 rewordings as mistranslations, `isDefEq` 57, and the equivalence check
none (no theorem affected; at most 14 % of theorems at 95 %), while every one of the 93 refuted mutants
stays flagged by all three, as soundness guarantees. None of the 56 mutants
that are themselves true was reported equivalent. See [docs/COVERAGE.md](docs/COVERAGE.md) for what
these checks cover and what they do not.

## Profiles

A profile is a versioned, digested, protected document pinning the toolchain, exporter, checker set (with per-checker exit-code contracts and, for external kernels, `role: kernel` and an argument template), binary digests, dependency packages with olean-tree digests, the sandbox mechanism and requirement, both permitted lists, target-scoped axiom patterns with their declared trust, the targets with their obligations and holes, resource limits and signing rules. `protected/` holds the pinned profiles, the protected index and the protected specifications. `profiles/drafts/` holds the drafts the profiles are pinned from, in two toolchain families: `lean-4.33.1-*` (the historical track: lean4export, con-leche, nanoda, lean4lean and con-ron provisioned as standalone binaries) and `lean-4.35.0-*` (the current track: the toolchain itself bundles `leanexport`, `leanchecker-paranoid`, `con-leche`, `con-ron`, `nanoda_bin` and `lean4lean`, declared as `kind: toolchain` checkers and pinned by digest like any other; lean-inductive-models is the one standalone kernel, and `lean-4.35.0-paranoid` adds `lake comparator --paranoid` as a required row). The domain drafts — `runtime-ffi`, `performance`, `security-high` — differ only in obligations and permitted lists, not in gate code.

## Integrations

* `integrations/quantum_qed/` — the release gate for Quantum_QED (RQCERT), a quantum error-correction prototype that emits a Lean 4 certificate with every analysis. The certificate is checked against a protected specification the generator cannot edit: ten fixed theorem statements, identical definitions, the certificate data as declared holes, `propext` as the only axiom. The README states what `passed` does and does not establish (no device-level claim, fidelity `review-pending`, analyzer runs only). This repository carries a frozen earlier certificate checked under `permitted_axioms: []` (`examples/quantum-arithmetic/`) and a CI workflow template for the consuming repository.
* `integrations/qedsoft/` — `qed-leaf adapt qedsoft`, a formal-tool adapter for QEDSoft (autoformalization of RTL hardware into Lean 4 contracts). It translates QED_LEAF's verdict into QEDSoft's fail-closed `PROVED` / `UNVERIFIED` / `BLOCKED` and attaches the axiom closures and declared trust. With it come an RTL policy that permits exactly the `bv_decide` native axiom family, scoped per target, and a strict variant that refuses it (`examples/rtl-hardware/`). Only the axiom closure tells a SAT-backed `bv_decide` proof from one normalisation closed.
* `integrations/vscode/` — `qed-leaf vscode init` writes VS Code tasks (*verify current file*, *verify project*, *pin dependencies*) whose problem matcher puts every failing theorem, and every `sorry` site, in the Problems panel.

## Requirements

Python 3.11+ and Lean via `elan` (the analyzer runs on Linux, macOS and Windows against any pinned release; the Gate at `standard`/`high` assurance needs Linux with Landlock ABI ≥ 4). The standalone tools are provisioned with `scripts/provision-tools.sh <dir> [--kernels] [--toolchain <name>]` — for Lean 4.33.1, lean4export and con-leche at their pins, and with `--kernels` nanoda, lean4lean and con-ron (cargo); for Lean 4.35.0 only lean-inductive-models, since the toolchain bundles the rest — then the profiles are pinned against the resulting binary digests. No third-party Python packages are required.

## Quick start

```bash
# 1. provision the pinned exporter and the Lean policy executable
scripts/provision-tools.sh ~/qedleaf-tools
(cd policy && lake build && cp .lake/build/bin/qedleaf-policy ~/qedleaf-tools/bin/)
export QEDLEAF_TOOLS_DIR=~/qedleaf-tools/bin

# 2. pin the profile against those binaries and index it
python -m qed_leaf profile pin profiles/drafts/lean-4.33.1-standalone.draft.json \
  --out protected/profiles/lean-4.33.1-standalone.v2.json --spec-dir protected/specs/pilot --force
python -m qed_leaf index update --profile protected/profiles/lean-4.33.1-standalone.v2.json --index protected/index.json

# 3. run the Gate on a candidate (optionally signed)
python -m qed_leaf verify --profile lean-4.33.1-standalone --protected protected \
  --candidate examples/pilot-candidate --output .qed-leaf

# or the analyzer, anywhere
python -m qed_leaf analyze --source examples/quantum-arithmetic/candidate \
  --protected examples/quantum-arithmetic/protected \
  --policy examples/quantum-arithmetic/qed-leaf-policy.json --output .qed-leaf --local-trust
```

## Testing

```bash
python -m unittest discover -s tests -v                      # Lean-dependent tests skip without the toolchain
QEDLEAF_TOOLS_DIR=~/qedleaf-tools/bin python -m unittest discover -s tests -v   # full suite incl. Lean/Python policy agreement
QEDLEAF_LIVE=0 python -m unittest discover -s tests            # skip the live-Lean module
```

Milestone reports, with the exact exit tests and evidence, are in `docs/milestones/` (M9 covers the Tier 0–4 work: retired Comparator, protected-spec checks, dependencies, cache, batch, red team, semantic mutation, Windows sandbox; M10 the benchmark statistics, the fourteen-fixture red team and the independent checkers con-leche, nanoda and lean4lean running live).

## Repository

```
qed_leaf/          analyzer (worker, Extract.lean, Vacuity.lean, analyze, diagnostics, batch, redteam, probes, proc, integrations)
qed_leaf/gate/     the Verify Gate
qed_leaf/advisor/  the Advisor (Mutate.lean, Fidelity.lean, lints, stale, vacuity, fidelity, InfoView.lean)
qed_leaf/sandbox/  qedleaf-landrun (Landlock) and qedleaf-winjob (Windows job object)
policy/            the Lean policy package and its proofs
protected/         pinned profiles, index, protected specifications
profiles/drafts/   domain profile drafts
examples/          pilot, quantum-arithmetic (candidate + protected), rtl-hardware, fidelity-bench (+ results)
integrations/      Quantum_QED workflow, QEDSoft adapter notes, VS Code tasks
tests/             unit, Gate, live-Lean and red-team suites
docs/              ARCHITECTURE.md, milestones/
```

## License

Apache License 2.0; see [LICENSE](LICENSE).
