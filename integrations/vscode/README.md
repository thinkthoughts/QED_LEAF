# VS Code × QED_LEAF

QED_LEAF findings as clickable entries in VS Code's **Problems** panel, next to the Lean extension's own
diagnostics. Nothing is installed into VS Code: a task runs the analyzer, a problem matcher reads its output.
Everything runs locally; no file leaves the machine.

## Set up (once per Lean project)

```
python -m qed_leaf vscode init <lean-project>
```

This writes, never overwriting an existing file unless `--force` is given:

* `.vscode/tasks.json`: three tasks. If a `tasks.json` already exists, they go to `.vscode/qed-leaf.tasks.json`
  instead, for you to copy across.
* `qed-leaf-policy.json`: a local development policy with
  * the project's own `lean-toolchain`;
  * the three standard axioms (`propext`, `Quot.sound`, `Classical.choice`);
  * the four default checkers (`lean-build`, `target-exists`, `axiom-policy`, `sorry-free`);
  * `targets: []`, because the tasks check every theorem;
  * every Lake build tree (`.lake/packages/*`, `.lake/build`), pinned by the digest of its loadable build files.
* `.qed-leaf/` is added to `.gitignore` if there is one. Reports contain theorem statements and copies of the sources.

The first `init` on a Mathlib project hashes Mathlib's whole build tree, which takes a while once. Later pins reuse a
stat-manifest cache.

The tasks call the Python interpreter and the QED_LEAF checkout that ran `init`, by absolute path. If either moves,
rerun `init --force`.

## Use

**Terminal → Run Task…** (or bind a key, see below):

| Task | Checks |
|---|---|
| `QED_LEAF: verify current file` | every theorem of the file in the editor (`--include ${relativeFile}`); imported project modules come from the pinned `.lake/build` |
| `QED_LEAF: verify project` | every theorem of every `.lean` file in the workspace (except `.lake/`, `.git/`, `.qed-leaf/`, `lakefile.lean`) |
| `QED_LEAF: pin dependencies (after lake build)` | re-digests the Lake build trees into the policy |

A run on a file with a `sorry`-backed lemma, a theorem that uses it, a clean theorem and a `native_decide`:

```
…\Demo.lean:3:9: error: QED_LEAF: theorem Demo.helper depends on `sorry` (sorryAx is in its axiom closure)
…\Demo.lean:5:9: error: QED_LEAF: theorem Demo.main_thm depends on `sorry` (sorryAx is in its axiom closure)
…\Demo.lean:9:9: error: QED_LEAF: theorem Demo.native uses non-permitted axiom(s): Demo.native._native.native_decide.ax_1_1
…\Demo.lean:3:9: warning: QED_LEAF: `sorry` is here (Lean: declaration uses `sorry`)
QED_LEAF FAILED: 1/4 theorems passed  [report c7e06a4c9ff9]
```

* There is one **error** per theorem that did not pass, on its declaration, with the reason:
  * depends on `sorry`;
  * non-permitted axiom;
  * not a theorem of the snapshot;
  * a failed protected-spec check;
  * could not be decided (timeout, build failure).
* There is one **warning** per place Lean reports `declaration uses 'sorry'`. That is where the `sorry` actually is,
  which is often not the theorem that fails: `main_thm` fails because of `helper`.
* When the build itself fails, Lean's errors are passed through, so an *inconclusive* run always says why.
* A passing theorem produces nothing. The last line is the verdict and the content-addressed report id
  (`.qed-leaf/reports/<id>.json`).

The task exits with code 2 whenever something did not pass, and VS Code then reports
*"terminated with exit code: 2"*. That is the expected signal; the Problems panel holds the details.

To verify the current file with a key, add this to `keybindings.json`:

```json
{ "key": "ctrl+alt+q", "command": "workbench.action.tasks.runTask", "args": "QED_LEAF: verify current file" }
```

## After `lake build`

Dependency build files reach Lean only if they match their pinned digest. After `lake build`, or a Mathlib update, a
run is **inconclusive** with *dependency digest mismatch*, and the summary line says to run
`QED_LEAF: pin dependencies`. QED_LEAF refuses to trust changed build files silently; re-pinning records that you
accept the new ones.

## What this policy is, and is not

`--all-theorems` makes every user-written theorem a target. Lean's auxiliary declarations (`_proof_1`, `match_1`,
equation lemmas, `_private.…`) are not targets, but they are still checked: a `sorry` inside one shows up in every
theorem that uses it.

The development policy answers *are my proofs complete and axiom-clean?*. It does not answer *is this the right
statement?*. For a release, list explicit `targets`, add a protected specification (`statement-match`,
`definition-hole`, `protected-audit`), and use `qed-leaf review` for the human fidelity decision.

## Trust boundary

The tasks pass `--local-trust`: they are meant for your own project. Compiled modules are cached in `.qed-leaf/cache`
inside the workspace and reused by content key. Before running the tasks on a checkout you did not write, delete any
`.qed-leaf/` directory it ships, or point `--output` outside the workspace.

This is Levels 1 and 2: findings after a run. Live feedback while typing (an InfoView panel) is a separate step.
