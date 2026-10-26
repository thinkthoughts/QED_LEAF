"""M5–M7 tests: STALE detection, deterministic lints, mutation operators,
vacuity probes. All advisory; none can change a Gate verdict.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from qed_leaf.advisor import lints, mutation, stale, vacuity
from qed_leaf.gate import export as export_mod, profile as profile_mod

REPO = Path(__file__).resolve().parent.parent
PROFILE = REPO / "protected/profiles/lean-4.33.1-standalone.v2.json"
FIX = REPO / "tests" / "fixtures"


class LintTests(unittest.TestCase):
    def setUp(self):
        self.prof = profile_mod.load(PROFILE)

    def test_forbidden_axiom_is_flagged_as_blocker(self):
        # a hand-built export where a profile target uses sorryAx
        exp = export_mod.Export(format_version="3.1.0", records=2)
        exp.decls["pilot_add_zero"] = export_mod.Decl("pilot_add_zero", "thm", None, None)
        exp.decls["sorryAx"] = export_mod.Decl("sorryAx", "axiom", None, None)
        exp.decls["pilot_add_zero_witness"] = export_mod.Decl("pilot_add_zero_witness", "thm", None, None)
        exp.closure = lambda roots: set(roots) | ({"sorryAx"} if "pilot_add_zero" in roots else set())
        findings = lints.lint_from_export(self.prof.doc, exp)
        rules = {(f.rule, f.target, f.severity) for f in findings}
        self.assertIn(("forbidden-axiom", "pilot_add_zero", "blocker"), rules)

    def test_clean_export_has_no_blockers(self):
        exp = export_mod.parse((FIX / "pilot.export.ndjson").read_text(encoding="utf-8"), "3.1.0")
        findings = lints.lint_from_export(self.prof.doc, exp)
        self.assertFalse([f for f in findings if f.severity == lints.BLOCKER], [f.to_json() for f in findings])


class MutationTests(unittest.TestCase):
    def test_operators_generate_mutants(self):
        src = "def f (n : Nat) : Nat := n + 1\n"
        muts = mutation.generate_mutants(src)
        self.assertTrue(any(label.startswith("arith +") for _, label, _ in muts))
        self.assertTrue(all(s != src for s, _, _ in muts))

    def test_report_scoring(self):
        r = mutation.MutationReport(target_defs=["f"])
        r.mutants = [mutation.Mutant("a", "l", "killed"), mutation.Mutant("b", "l", "survived"),
                     mutation.Mutant("c", "l", "invalid")]
        self.assertAlmostEqual(r.score, 0.5)
        self.assertEqual(r.to_json()["severity"], "reviewer-required")


class StaleTests(unittest.TestCase):
    def _fake_cert(self, tmp: Path, source_digest: str, protected_digest: str) -> Path:
        cert = {"effective_outcome": "passed",
                "statement": {"qedleaf": {"evidence": {"candidate": {"source_digest": source_digest,
                                                                     "import_closure_digest": "x"},
                                                       "protected": {"digest": protected_digest}}}}}
        p = tmp / "cert.json"
        p.write_text(json.dumps(cert), encoding="utf-8")
        return p

    def test_unchanged_is_not_stale(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            cand = tmp / "cand"; cand.mkdir()
            (cand / "Solution.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
            spec = tmp / "spec"; spec.mkdir()
            (spec / "lakefile.toml").write_text("name=\"x\"\n", encoding="utf-8")
            (spec / "lean-toolchain").write_text("leanprover/lean4:v4.33.1\n", encoding="utf-8")
            from qed_leaf.gate import workspace
            from qed_leaf.gate.hashing import digest_json
            report = workspace.inspect_candidate(cand, ["Solution"], "", {"max_files": 100, "max_source_bytes": 1 << 20})
            src_digest = digest_json({k: v for k, v in report.files.items()})
            prot_digest, _ = workspace.digest_tree(spec)
            cert = self._fake_cert(tmp, src_digest, prot_digest)
            r = stale.is_stale(cert, cand, spec, ["Solution"])
            self.assertFalse(r["stale"], r)

    def test_edit_makes_stale(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            cand = tmp / "cand"; cand.mkdir()
            (cand / "Solution.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
            spec = tmp / "spec"; spec.mkdir()
            (spec / "lakefile.toml").write_text("name=\"x\"\n", encoding="utf-8")
            (spec / "lean-toolchain").write_text("leanprover/lean4:v4.33.1\n", encoding="utf-8")
            cert = self._fake_cert(tmp, "0" * 64, "1" * 64)  # digests that won't match
            r = stale.is_stale(cert, cand, spec, ["Solution"])
            self.assertTrue(r["stale"])
            self.assertTrue(r["changed"])


@unittest.skipUnless(shutil.which("lean") and os.environ.get("QEDLEAF_TOOLCHAIN") or shutil.which("lean"),
                     "needs Lean for the live vacuity probe")
class VacuityProbeLiveTests(unittest.TestCase):
    """The probe distinguishes contradictory hypotheses (vacuous) from consistent ones."""

    def _run(self, body: str) -> int:
        with tempfile.TemporaryDirectory() as t:
            f = Path(t) / "Probe.lean"
            f.write_text(body, encoding="utf-8")
            env = {**os.environ, "ELAN_TOOLCHAIN": "leanprover/lean4:v4.33.1"}
            proc = subprocess.run(["lean", str(f)], capture_output=True, text=True, env=env, timeout=300)
            return proc.returncode, proc.stdout + proc.stderr

    def test_contradictory_hypotheses_prove_false(self):
        code, out = self._run("example (n : Nat) (h1 : n < 3) (h2 : n > 5) : False := by omega\n")
        self.assertEqual(code, 0, out)
        self.assertNotIn("sorry", out)  # omega closed it -> vacuous

    def test_consistent_hypotheses_do_not_prove_false(self):
        code, out = self._run("example (n : Nat) (h1 : n < 3) : False := by first | omega | sorry\n")
        # falls through to sorry: omega could not derive False -> not vacuous
        self.assertIn("sorry", out)


if __name__ == "__main__":
    unittest.main()
