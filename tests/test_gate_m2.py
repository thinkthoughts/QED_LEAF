"""M2 exit tests that do not need a full sandboxed build.

The end-to-end scenarios (known-good passes; weakened statement fails;
deleted checker inconclusive; unapproved axiom fails) run in
``tests/test_redteam.py`` and ``RedTeamHappyPath`` because they need real
Lean. Here we test the export auditor, the workspace guards, the Lean policy
executable, and the pre-check/Lean agreement — all quickly.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from qed_leaf.gate import decide, export as export_mod, profile as profile_mod, workspace
from qed_leaf.gate.evidence import Evidence

from profiles_under_test import profile_path

REPO = Path(__file__).resolve().parent.parent
PROFILE = profile_path("standalone")
TOOLS = os.environ.get("QEDLEAF_TOOLS_DIR", "")
FIX = REPO / "tests" / "fixtures"


def load_profile():
    return profile_mod.load(PROFILE)


class ExportAuditTests(unittest.TestCase):
    def test_axiom_and_sorry_closures(self):
        # a fixture export captured from real lean4export (checked in)
        good = export_mod.parse((FIX / "pilot.export.ndjson").read_text(encoding="utf-8"), "3.1.0")
        self.assertTrue(good.well_formed)
        self.assertEqual(good.logical_ledger("pilot_add_zero"), [])
        sorry = export_mod.parse((FIX / "sorry.export.ndjson").read_text(encoding="utf-8"), "3.1.0")
        self.assertEqual(sorry.logical_ledger("oops"), ["sorryAx"])
        axiom = export_mod.parse((FIX / "axiom.export.ndjson").read_text(encoding="utf-8"), "3.1.0")
        self.assertEqual(axiom.logical_ledger("oops2"), ["bad"])

    def test_malformed_and_wrong_format(self):
        self.assertFalse(export_mod.parse("", "3.1.0").well_formed)
        self.assertFalse(export_mod.parse("{oops", "3.1.0").well_formed)
        truncated = (FIX / "pilot.export.ndjson").read_text(encoding="utf-8")
        e = export_mod.parse(truncated[: len(truncated) // 2], "3.1.0")
        self.assertFalse(e.well_formed)
        e = export_mod.parse((FIX / "pilot.export.ndjson").read_text(encoding="utf-8"), "9.9.9")
        self.assertFalse(e.well_formed)  # format-version mismatch


class WorkspaceGuardTests(unittest.TestCase):
    def test_candidate_artifacts_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = Path(tmp)
            (cand / "Solution.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
            (cand / "Solution.olean").write_text("fake", encoding="utf-8")
            report = workspace.inspect_candidate(cand, ["Solution"], "leanprover/lean4:v4.33.1", {"max_files": 100, "max_source_bytes": 1 << 20})
            self.assertIn("Solution.olean", report.refused)

    def test_candidate_toolchain_pin_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = Path(tmp)
            (cand / "Solution.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
            (cand / "lean-toolchain").write_text("leanprover/lean4:v4.33.0\n", encoding="utf-8")
            report = workspace.inspect_candidate(cand, ["Solution"], "leanprover/lean4:v4.33.1", {"max_files": 100, "max_source_bytes": 1 << 20})
            self.assertFalse(report.pins_match)

    def test_candidate_manifest_is_a_pin_mismatch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = Path(tmp)
            (cand / "Solution.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
            (cand / "lake-manifest.json").write_text('{"packages":[]}', encoding="utf-8")
            report = workspace.inspect_candidate(cand, ["Solution"], "leanprover/lean4:v4.33.1", {"max_files": 100, "max_source_bytes": 1 << 20})
            self.assertFalse(report.pins_match)

    def test_symlink_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            cand = Path(tmp)
            (cand / "Solution.lean").write_text("theorem t : True := trivial\n", encoding="utf-8")
            try:
                (cand / "evil.lean").symlink_to("/etc/passwd")
            except OSError as error:  # Windows without Developer Mode cannot create symlinks at all
                self.skipTest(f"platform refuses to create symlinks: {error}")
            with self.assertRaises(ValueError):
                workspace.inspect_candidate(cand, ["Solution"], "leanprover/lean4:v4.33.1", {"max_files": 100, "max_source_bytes": 1 << 20})


POLICY_EXE = next((p for p in (Path(TOOLS) / "qedleaf-policy", Path(TOOLS) / "qedleaf-policy.exe") if TOOLS and p.exists()), None)


@unittest.skipUnless(POLICY_EXE is not None, "needs QEDLEAF_TOOLS_DIR/qedleaf-policy")
class LeanPolicyExecutableTests(unittest.TestCase):
    """Patch 2: the Lean policy is authoritative; the Python pre-check is never more permissive."""

    def _decide(self, ev: dict) -> tuple[str, int]:
        prof = load_profile()
        with tempfile.TemporaryDirectory() as tmp:
            pj = Path(tmp) / "p.json"
            ej = Path(tmp) / "e.json"
            pj.write_text(json.dumps(prof.doc, sort_keys=True), encoding="utf-8")
            ej.write_text(json.dumps(ev, sort_keys=True), encoding="utf-8")
            proc = subprocess.run([str(POLICY_EXE), str(pj), str(ej)],
                                  capture_output=True, text=True, timeout=120)
            out = json.loads(proc.stdout.strip().splitlines()[-1])
            return out["outcome"], proc.returncode

    def _good_evidence(self) -> Evidence:
        prof = load_profile()
        ev = Evidence(profile_id=prof.id, profile_digest=prof.digest, toolchain_matches=True, sandbox_ok=True,
                      protected_digest_matches=True, candidate_pins_match=True, export_well_formed=True,
                      export_format_version="3.1.0")
        ev.targets_present = list(prof.target_names)
        for t in prof.target_names:
            for c in prof.required_checkers:
                ev.set_cell(c, t, "accepted")
            ev.ledgers[t] = {"logical": [], "execution": []}
        ev.obligations.append({"target": "pilot_add_zero", "obligation": "nonvacuous", "satisfied": True, "detail": ""})
        return ev

    def test_lean_and_python_agree_on_good_evidence(self):
        ev = self._good_evidence().to_json()
        outcome, code = self._decide(ev)
        self.assertEqual(outcome, "passed")
        self.assertEqual(code, 0)
        self.assertEqual(decide.precheck(load_profile(), ev), "passed")

    def test_lean_and_python_agree_across_mutations(self):
        prof = load_profile()
        base = self._good_evidence()
        mutations = []
        for state in ("rejected", "timeout", "crash", "not-run", "unsupported"):
            ev = self._good_evidence()
            ev.set_cell("leanchecker", "pilot_add_zero", state)
            mutations.append(ev)
        for flag in ("toolchain_matches", "sandbox_ok", "export_well_formed", "candidate_pins_match"):
            ev = self._good_evidence()
            setattr(ev, flag, False)
            mutations.append(ev)
        ev = self._good_evidence(); ev.ledgers["pilot_add_zero"] = {"logical": ["sorryAx"], "execution": []}; mutations.append(ev)
        ev = self._good_evidence(); ev.disagreement = True; mutations.append(ev)
        ev = self._good_evidence(); ev.obligations = []; mutations.append(ev)
        for ev in mutations:
            doc = ev.to_json()
            lean_outcome, code = self._decide(doc)
            py_outcome = decide.precheck(prof, doc)
            # never-more-permissive: if Python says passed, Lean must say passed
            if py_outcome == "passed":
                self.assertEqual(lean_outcome, "passed")
            self.assertNotEqual(lean_outcome, "passed")
            self.assertEqual({"passed": 0, "failed": 1, "inconclusive": 2}[lean_outcome], code)

    def test_pattern_permitted_axiom_agrees_in_lean_and_python(self):
        prof = load_profile()
        doc = dict(prof.doc)
        doc["permitted_axiom_patterns"] = [{"pattern": "{target}._native.bv_decide.*", "trust": "Lean compiler + LRAT checker"}]
        ev = self._good_evidence()
        ev.ledgers["pilot_add_zero"] = {"logical": ["pilot_add_zero._native.bv_decide.ax_1_5"], "execution": []}
        with tempfile.TemporaryDirectory() as tmp:
            pj = Path(tmp) / "p.json"; ej = Path(tmp) / "e.json"
            pj.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
            ej.write_text(json.dumps(ev.to_json(), sort_keys=True), encoding="utf-8")
            proc = subprocess.run([str(POLICY_EXE), str(pj), str(ej)], capture_output=True, text=True, timeout=120)
            lean_outcome = json.loads(proc.stdout.strip().splitlines()[-1])["outcome"]
        self.assertEqual(lean_outcome, "passed")
        self.assertEqual(decide.explain(doc, ev.to_json())["outcome"], "passed")
        # the same axiom under another target's name is refused by both
        ev.ledgers["pilot_add_zero"] = {"logical": ["pilot_add_zero_witness._native.bv_decide.ax_1_5"], "execution": []}
        with tempfile.TemporaryDirectory() as tmp:
            pj = Path(tmp) / "p.json"; ej = Path(tmp) / "e.json"
            pj.write_text(json.dumps(doc, sort_keys=True), encoding="utf-8")
            ej.write_text(json.dumps(ev.to_json(), sort_keys=True), encoding="utf-8")
            proc = subprocess.run([str(POLICY_EXE), str(pj), str(ej)], capture_output=True, text=True, timeout=120)
            lean_outcome = json.loads(proc.stdout.strip().splitlines()[-1])["outcome"]
        self.assertEqual(lean_outcome, "failed")
        self.assertEqual(decide.explain(doc, ev.to_json())["outcome"], "failed")

    def test_evidence_roundtrips_through_lean(self):
        # the Lean parser accepts exactly the Gate's evidence document
        ev = self._good_evidence().to_json()
        outcome, _ = self._decide(ev)
        self.assertIn(outcome, ("passed", "failed", "inconclusive"))


if __name__ == "__main__":
    unittest.main()
