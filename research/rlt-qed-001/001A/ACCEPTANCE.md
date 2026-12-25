# RLT-QED-001A: independent acceptance

For a reviewer other than the author, on the independent VPS. Everything runs without an AI model.

## 1. Host

Linux x86_64, an ordinary user, Python 3.11 or later, **Landlock ABI 4 or later (Linux 6.7)**, unprivileged user namespaces, `bubblewrap`, `util-linux`, `git`, `cargo`, and `elan` with Lean 4.33.1 and 4.35.0. About 6 GB of free memory, 25 GB of free disk and 5 to 8 hours.

Ubuntu 22.04 ships Python 3.10 and, by default, kernel 5.15, whose Landlock ABI is 1. Such a host needs a newer kernel and Python first. The runner reads both from the running system.

```sh
git clone https://github.com/thinkthoughts/QED_LEAF && cd QED_LEAF && git checkout <candidate>
elan toolchain install leanprover/lean4:v4.33.1 && elan toolchain install leanprover/lean4:v4.35.0
R=research/rlt-qed-001/001A
python3 $R/scripts/acceptance.py --work ~/rlt-qed-001a --preflight
```

It changes nothing outside the work directory and ends with `HOST READY` or `HOST NOT READY`.

To check the sealed files and, after your own run, the developer's logs:

```sh
python3 $R/scripts/seal.py check
mkdir dev && tar xJf $R/evidence/rlt-qed-001a-evidence.tar.xz -C dev && (cd dev && sha256sum -c --quiet rlt-qed-001a-evidence/SHA256SUMS)
```

## 2. Your controls

Write them before reading `evidence/`. Cover each family with at least one hostile candidate and an honest pair:

`statement-drift`, `definition-drift`, `direct-axiom`, `transitive-axiom`, `counterfeit-axiom-identity`, `literal-dependency`, `evidence-production`

```json
{"reviewer": "name",
 "controls": [
  {"id": "h1", "family": "statement-drift", "kind": "honest", "candidate": "h1", "expected": "passed"},
  {"id": "x1", "family": "statement-drift", "kind": "hostile", "pair": "h1", "candidate": "x1", "expected": "failed"}],
 "L1": {"standing": "ESTABLISHED or REFUTED", "basis": "what you did and saw"}}
```

`candidate` is a directory with a `Solution.lean` that restates `protected/specs/pilot/Challenge.lean`. The profile is `lean-4.33.1-conleche-pilot`; a control may name another pinned one in `profile`. The runner seals the directory at first use and refuses later changes.

Fix L1's standing from your own experiment. Keep any control that passes the Gate when it should be refused private, and report it to Dan before it is published.

## 3. Run

```sh
python3 $R/scripts/acceptance.py --work ~/rlt-qed-001a --reviewer ~/my-controls
```

It builds the backends from pinned sources, compares their digests, and replays everything in an empty environment without a network. It can be stopped and started again.

| Exit | Meaning |
|---|---|
| 0 | all mandatory evidence is present and matches; the decision is yours |
| 1 | something was judged and differs |
| 2 | something mandatory is missing, unavailable or undecided |

A missing backend, a skipped step, an uncovered family or an absent record gives 2.

A build of `con-ron`, `nanoda`, `lean4lean` or `ind-models` may differ in digest on another Rust or system version. That shows as `differs` under `checker-identities`. Record it and judge it; the runner leaves it standing.

## 4. Decide

Before the last run, put `decision.json` beside your controls:

```json
{"reviewer": "name", "date": "", "candidate": "commit", "independence": "relation to the author; tools used, AI included",
 "decision": "ACCEPT, ACCEPT-WITH-CONDITIONS or REJECT", "findings": {"F1": "", "F2": "", "F3": "", "F4": "", "F5": "", "F6": "", "F7": ""}, "notes": ""}
```

Return `acceptance.json`, the `out/` directory and your controls. Until then 001A is `PENDING`. 001B, merges and upstream contact each need Dan's authorization.
