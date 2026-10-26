# Stage-level cost profile (paper Section 6.5, RQ4)

`scripts/profile_stages.py` runs the Gate repeatedly on one candidate under one profile and reports
medians per stage from the Gate's own process records (wall seconds, CPU seconds, peak RSS), cold and
warm. The Gate shares nothing between runs except the toolchain and the pinned dependency trees, so
"warm" is the page cache only; "cold" drops it first (root), and whether that worked is recorded.

## Tiers

Stage costs scale with the **exported environment** (the import closure that `leanexport`, con-leche,
nanoda and lean4lean see), not with the number of candidate files: a one-file candidate that imports
all of Mathlib costs the same as a twenty-file one. The tiers are therefore defined by import closure.

| tier | environment | profile | candidate | where it runs |
|---|---|---|---|---|
| `core` | `Init`/`Std`/`Lean` only (the pilot) | `lean-4.33.1-conleche-pilot` (con-leche required) or `lean-4.33.1-kernels` (nanoda, lean4lean as well) | `tests/redteam/r00_good` | CI `gate` job (the committed numbers) and any machine |
| `mathlib-narrow` | one Mathlib file, e.g. `Mathlib.Data.Nat.Basic` | a variant of the pilot profile that pins the Mathlib olean tree | a Challenge/Solution pair over that import | a node with the Mathlib cache |
| `mathlib-full` | `import Mathlib` | same pin | same pair over `import Mathlib` | a large node (cores and tens of GB for lean4lean and nanoda on the full export) |

The two Mathlib tiers are the same command as `core` with a different profile and candidate; nothing in
the harness is Mathlib-specific.

## Preparing a Mathlib tier

1. Toolchain: the profile pins `leanprover/lean4:v4.33.1`; take the last Mathlib commit whose
   `lean-toolchain` is `v4.33.1` (`git log -S v4.33.1 -- lean-toolchain`), clone it, and fetch the
   oleans with `lake exe cache get` (network, outside the Gate). Check `uname -m`: an aarch64
   node needs its own profile pin, because every binary digest differs from CI's x86_64 values.
2. Digest the tree: `python -c "from qed_leaf.gate.hashing import digest_tree, is_dependency_artifact; print(digest_tree(Path('mathlib4/.lake/build/lib/lean'), include=is_dependency_artifact)[0])"`.
3. Protected spec: copy `protected/specs/pilot` to `protected/specs/mathlib-<tier>`, add
   `[[require]] name = "mathlib" path = ".lake/packages/mathlib"` to `lakefile.toml`, the matching
   path entry to `lake-manifest.json` (see `tests/redteam/r23_dependency/spec` for the shape), and a
   `Challenge.lean` with the targets over the chosen import.
4. Profile: copy `profiles/drafts/lean-4.33.1-conleche-pilot.draft.json`, set `protected.spec`,
   `targets`, `dependencies.packages = [{"name": "mathlib", "url": …, "rev": <commit>, "package_dir": <abs path>, "olean_digest": <step 2>}]`,
   raise `limits.memory_mb` (lean4lean and nanoda on a full-Mathlib export need tens of GB) and
   `limits.wall_seconds` (hours), and pin it: `python -m qed_leaf profile pin <draft> --out protected/profiles/<id>.v1.json --spec-dir protected/specs/mathlib-<tier> --tools-dir "$QEDLEAF_TOOLS_DIR"` then `python -m qed_leaf index update …`.
   The raised limits are part of the preregistration for that tier: write them down before the run.
5. Run: `python scripts/profile_stages.py --tier mathlib-full --profile <id> --candidate <dir> --reps 5 --out results/profiling`.
   On a shared node pin the CPUs (`taskset -c …`) and keep `load_average_at_start` from the JSON in
   the report; use `sudo -n` for the cache drop or report `cache_dropped: false`.

## What the numbers mean

Every stage row is a process the Gate ran under its sandbox; `max_rss_kb` is that process tree's
peak. The `whole run` row is the Gate's own `resources` record (wall from profile load to certificate).
The LaTeX table (`<tier>.tex`) is what Section 6.5 of the paper includes; its caption must name the
machine, the commit and the CI run id (or the node) from the JSON `meta`.
