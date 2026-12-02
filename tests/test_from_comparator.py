"""scripts/from_comparator.py on the two layouts the Riemann Hypothesis formalisations use.

The leanprover-community development keeps a self-contained `Challenge.lean` in `src/` with everything else. The GRH
editions (lsernau/grh-lean: `grh`, `grh-compact`) keep it at the project root (`srcDir = ".."` on its library), and
it imports `src/Statements.lean`, which defines what the five theorems mean. That file is specification: it must be
protected with the challenge and kept out of the candidate, or a candidate could weaken the definitions it is judged
by.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))
import from_comparator  # noqa: E402

COMPARATOR = {"challenge_module": "Challenge", "solution_module": "Main",
              "theorem_names": ["riemannHypothesis", "riemannZeta_eq_zero_re"], "definition_names": [],
              "permitted_axioms": ["propext", "Quot.sound", "Classical.choice"], "enable_nanoda": True}
MANIFEST = {"version": "1.1.0", "packagesDir": ".lake/packages", "name": "GRH", "lakeDir": ".lake",
            "packages": [{"type": "git", "scope": "leanprover-community", "name": "mathlib", "rev": "56a00585",
                          "url": "https://github.com/leanprover-community/mathlib4", "inherited": False,
                          "manifestFile": "lake-manifest.json", "configFile": "lakefile.lean"}]}
GRH_LAKEFILE = """name = "GRH"
srcDir = "src"
defaultTargets = ["Lib", "New", "Main"]
moreLeanArgs = ["--tstack=400000"]

[leanOptions]
autoImplicit = false

[[require]]
name = "mathlib"
git = "https://github.com/leanprover-community/mathlib4"
rev = "56a005855ea17e0b0958f73ec801ae140b0a1679"

[[lean_lib]]
name = "Lib"
globs = ["Lib.+"]

[[lean_lib]]
name = "New"
globs = ["New.+"]

[[lean_lib]]
name = "Main"
roots = ["Statements", "Main"]

[[lean_lib]]
name = "Challenge"
srcDir = ".."
"""


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


@unittest.skipUnless(shutil.which("git"), "needs git")
class LayoutTests(unittest.TestCase):
    def _project(self, files: dict[str, str]) -> tuple[Path, str]:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "project"
        for rel, text in {"lean-toolchain": "leanprover/lean4:v4.35.0\n", ".gitignore": "/.lake\n",
                          "comparator.json": json.dumps(COMPARATOR), "lake-manifest.json": json.dumps(MANIFEST),
                          **files}.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text, encoding="utf-8")
        olean = root / ".lake/packages/mathlib/.lake/build/lib/lean/Mathlib.olean"
        olean.parent.mkdir(parents=True)
        olean.write_bytes(b"olean")
        _git(root, "init", "-q")
        _git(root, "add", "-A")
        _git(root, "commit", "-q", "-m", "fixture")
        return root, _git(root, "rev-parse", "HEAD")

    def _convert(self, root: Path, commit: str, *extra: str) -> Path:
        out = root.parent / "gate"
        subprocess.run([sys.executable, str(REPO / "scripts" / "from_comparator.py"), "--project", str(root), "--commit",
                        commit, "--out", str(out), "--spec", "s", *extra], check=True, capture_output=True, text=True,
                       cwd=REPO, env=dict(os.environ, PYTHONPATH=str(REPO), PYTHONIOENCODING="utf-8"))
        return out

    def _draft(self, out: Path) -> dict:
        return json.loads(next((out / "protected").glob("*.draft.json")).read_text(encoding="utf-8"))

    def test_the_grh_layout_protects_the_statements_the_challenge_imports(self):
        root, commit = self._project({
            "lakefile.toml": GRH_LAKEFILE,
            "Challenge.lean": "import Statements\n\n/-! with `sorry`; imports only `src/Statements.lean` -/\n\n"
                              "theorem riemannHypothesis : RiemannHypothesis := by\n  sorry\n",
            "src/Statements.lean": "import Mathlib\n\ndef RiemannZetaZerosOnLine : Prop := True\n",
            "src/Main.lean": "import Statements\nimport Lib.A\n\ntheorem riemannHypothesis : RiemannHypothesis := sorry\n",
            "src/Lib/A.lean": "import Mathlib\n", "src/New/B.lean": "import Lib.A\n"})
        out = self._convert(root, commit, "--replay-jobs", "8")
        spec = out / "protected" / "specs" / "s"
        self.assertEqual(sorted(p.name for p in spec.glob("*.lean")), ["Challenge.lean", "Statements.lean"])
        lake = tomllib.loads((spec / "lakefile.toml").read_text(encoding="utf-8"))
        libs = {lib["name"]: lib for lib in lake["lean_lib"]}
        self.assertNotIn("srcDir", libs["Challenge"])                # laid at the workspace root with the rest
        self.assertNotIn("srcDir", lake)
        candidate = sorted(p.relative_to(out / "candidate").as_posix() for p in (out / "candidate").rglob("*.lean"))
        self.assertEqual(candidate, ["Lib/A.lean", "Main.lean", "New/B.lean"])
        draft = self._draft(out)
        self.assertEqual(draft["protected"]["modules"], ["Challenge", "Statements"])
        self.assertEqual(draft["candidate"], {"modules": ["Main"], "source_roots": ["Lib", "New"]})
        checkers = {c["name"]: c for c in draft["checkers"]}
        self.assertEqual((checkers["leanchecker"]["mode"], checkers["leanchecker"]["jobs"]), ("per-module", 8))
        self.assertNotIn("args", checkers["leanchecker"])
        self.assertTrue(checkers["leanchecker-paranoid"]["solo"])  # a `--fresh` replay: last, alone
        self.assertFalse(checkers["nanoda"].get("solo", False))
        self.assertNotIn("memory_mb", checkers["leanchecker"])
        self.assertNotIn("fallback_level", checkers["leanchecker"])

    def test_the_replays_memory_limit_fallback_view_and_dropped_rows(self):
        """One run that decides at the RH development's size: each replay process capped below the profile's limit,
        a module the kernel gives up on replayed against the compiler's view, and the two advisory kernels that
        cannot finish at that size (lean4lean, the solo paranoid replay) left out of the profile."""
        root, commit = self._project({
            "lakefile.toml": GRH_LAKEFILE,
            "Challenge.lean": "import Statements\n\ntheorem riemannHypothesis : RiemannHypothesis := by\n  sorry\n",
            "src/Statements.lean": "import Mathlib\n\ndef RiemannZetaZerosOnLine : Prop := True\n",
            "src/Main.lean": "import Statements\n\ntheorem riemannHypothesis : RiemannHypothesis := sorry\n"})
        out = self._convert(root, commit, "--replay-jobs", "128", "--replay-memory-mb", "131072", "--replay-fallback",
                            "exported", "--drop", "lean4lean,leanchecker-paranoid")
        draft = self._draft(out)
        checkers = {c["name"]: c for c in draft["checkers"]}
        self.assertEqual({k: checkers["leanchecker"][k] for k in ("mode", "jobs", "memory_mb", "fallback_level")},
                         {"mode": "per-module", "jobs": 128, "memory_mb": 131072, "fallback_level": "exported"})
        self.assertNotIn("lean4lean", checkers)
        self.assertNotIn("leanchecker-paranoid", checkers)
        self.assertIn("nanoda", checkers)
        for name in ("lean4lean", "leanchecker-paranoid"):
            self.assertNotIn(name, draft["binaries"], "a binary no row describes cannot be pinned")
        self.assertIn("nanoda", draft["binaries"])
        shutil.rmtree(out)
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self._convert(root, commit, "--drop", "con-leche")                 # a required row stays
        self.assertIn("required row", caught.exception.stderr)
        shutil.rmtree(out, ignore_errors=True)                                 # the refusal came after the copy
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self._convert(root, commit, "--replay-fallback", "exported")       # needs the per-module replay
        self.assertIn("--replay-jobs", caught.exception.stderr)

    def test_a_self_contained_challenge_in_src_keeps_the_statements_in_the_candidate(self):
        # the leanprover-community development: `Challenge` imports only Mathlib, `Main` imports `Statements`
        root, commit = self._project({
            "lakefile.toml": GRH_LAKEFILE.replace('srcDir = ".."\n', 'roots = ["Challenge"]\n'),
            "src/Challenge.lean": "import Mathlib\n\ndef RiemannZetaZerosOnLine : Prop := True\n",
            "src/Statements.lean": "import Mathlib\n", "src/Main.lean": "import Statements\n",
            "src/Lib/A.lean": "import Mathlib\n"})
        out = self._convert(root, commit)
        draft = self._draft(out)
        self.assertEqual(draft["protected"]["modules"], ["Challenge"])
        self.assertEqual(sorted(draft["candidate"]["source_roots"]), ["Lib", "Statements"])
        self.assertNotEqual(next(c for c in draft["checkers"] if c["name"] == "leanchecker").get("mode"), "per-module")

    def test_another_library_with_its_own_srcdir_is_refused(self):
        root, commit = self._project({
            "lakefile.toml": GRH_LAKEFILE.replace('globs = ["New.+"]', 'globs = ["New.+"]\nsrcDir = "elsewhere"'),
            "Challenge.lean": "import Mathlib\n", "src/Main.lean": "import Mathlib\n"})
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            self._convert(root, commit)
        self.assertIn("srcDir of its own", caught.exception.stderr)


class HeaderImportTests(unittest.TestCase):
    def test_header_forms(self):
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "X.lean"
            path.write_text("/- a comment\n  import NotThis -/\nmodule\n\n-- a line comment\npublic import A.B\n"
                            "import all C\nmeta import D\nimport E import F\n\n/-! docs: import G -/\n"
                            "theorem x : True := trivial\nimport H\n", encoding="utf-8")
            self.assertEqual(from_comparator.header_imports(path), ["A.B", "C", "D", "E", "F"])


if __name__ == "__main__":
    unittest.main()
