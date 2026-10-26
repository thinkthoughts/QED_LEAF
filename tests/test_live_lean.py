"""Live-Lean exit tests for Tiers 1–4 (skipped without the pinned Lean; set QEDLEAF_LIVE=0 to skip).

Every test here runs the real toolchain through the analyzer: nothing is stubbed and no result is
asserted that the run did not produce.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from qed_leaf import redteam
from qed_leaf.analyze import run_analysis
from qed_leaf.batch import run_batch
from qed_leaf.probes import vacuity_probe
from qed_leaf.worker import TOOLCHAIN, extract, snapshot

REPO = Path(__file__).resolve().parent.parent
QUANTUM = REPO / "examples" / "quantum-arithmetic"
LIVE = shutil.which("lean") is not None and os.environ.get("QEDLEAF_LIVE", "1") != "0"


def lean_has(toolchain: str) -> bool:
    elan = shutil.which("elan")
    if not elan:
        return False
    out = subprocess.run([elan, "toolchain", "list"], capture_output=True, text=True, timeout=60).stdout
    return toolchain.split(":")[-1] in out


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class WorkerLiveTests(unittest.TestCase):
    def test_cache_makes_the_second_extraction_free(self):
        files = snapshot(REPO / "examples" / "pilot" / "source")
        with tempfile.TemporaryDirectory() as t:
            cache = Path(t) / "cache"
            first = extract(files, timeout=300, cache_dir=cache, extra_names=["pilot"], run_root=Path(t) / "runs")
            self.assertEqual(first["status"], "passed", first.get("reason"))
            self.assertEqual(first["cache"]["hits"], [])
            second = extract(files, timeout=300, cache_dir=cache, extra_names=["pilot"], run_root=Path(t) / "runs")
        self.assertEqual(second["status"], "passed")
        self.assertEqual(second["cache"]["misses"], [])
        self.assertEqual(second["logs"], [])                 # not one Lean process was spawned
        self.assertEqual(second["facts"], first["facts"])

    def test_independent_modules_compile_in_one_wave(self):
        files = {"A.lean": "theorem a : 1 + 1 = 2 := rfl\n", "B.lean": "theorem b : 2 + 2 = 4 := rfl\n",
                 "C.lean": "import A\nimport B\ntheorem c : 1 + 1 = 2 ∧ 2 + 2 = 4 := ⟨a, b⟩\n"}
        with tempfile.TemporaryDirectory() as t:
            r = extract(files, timeout=300, jobs=2, extra_names=["c"], run_root=Path(t) / "runs")
        self.assertEqual(r["status"], "passed", r.get("reason"))
        self.assertEqual(r["waves"], [["A", "B"], ["C"]])
        self.assertIn("c", {f["name"] for f in r["facts"]})

    @unittest.skipUnless(lean_has("leanprover/lean4:v4.34.0"), "a second toolchain (4.34.0) must be installed")
    def test_policy_pins_the_toolchain_not_the_environment(self):
        files = {"P.lean": "theorem p : True := trivial\n"}
        with tempfile.TemporaryDirectory() as t:
            r = extract(files, timeout=300, toolchain="leanprover/lean4:v4.34.0", extra_names=["p"], run_root=Path(t) / "runs")
        self.assertEqual(r["status"], "passed", r.get("reason"))
        self.assertIn("version 4.34.0,", r["version"])
        self.assertNotIn("4.33.1", r["version"])


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class AdapterIsolationLiveTests(unittest.TestCase):
    """Found verifying a third-party benchmark: a candidate's notation applied to QED_LEAF's own driver code, because
    the driver was parsed after the candidate's modules were imported. The adapters are now separate modules
    compiled before any candidate code is in scope; the driver is only imports plus a bare keyword."""

    HOSTILE = ('notation (priority := high) "[" x "]" => x\n'            # hijacks list literals such as `[]`
               'theorem hostile_ok (n : Nat) : n + 0 = n := Nat.add_zero n\n')

    def test_candidate_notation_cannot_reach_the_adapter(self):
        files = {"Hostile.lean": self.HOSTILE}
        with tempfile.TemporaryDirectory() as t:
            ex = extract(files, timeout=300, extra_names=["hostile_ok"], run_root=Path(t) / "runs")
            vac = vacuity_probe(files, ["hostile_ok"], timeout=300, run_root=Path(t) / "runs")
        self.assertEqual(ex["status"], "passed", ex.get("reason", "") + str(ex.get("detail", ""))[:500])
        fact = next(f for f in ex["facts"] if f["name"] == "hostile_ok")
        self.assertEqual((fact["kind"], fact["axioms"]), ("theorem", []))
        self.assertEqual(vac["status"], "passed", vac.get("reason", "") + str(vac.get("detail", ""))[:500])
        self.assertFalse(vac["results"]["hostile_ok"]["contradictory"])


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class DependencyLiveTests(unittest.TestCase):
    """A pinned dependency olean tree: compiled here, digested, then put on LEAN_PATH only if the digest matches."""

    def test_dependency_tree_is_verified_then_importable(self):
        from qed_leaf.gate.hashing import digest_tree, is_dependency_artifact
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            dep_src = tmp / "dep-src"; dep_src.mkdir()
            (dep_src / "QEDLeafDep.lean").write_text("theorem dep_add_comm (a b : Nat) : a + b = b + a := Nat.add_comm a b\n",
                                                     encoding="utf-8")
            dep = extract({"QEDLeafDep.lean": (dep_src / "QEDLeafDep.lean").read_text(encoding="utf-8")}, timeout=300,
                          extra_names=["dep_add_comm"], run_root=tmp / "dep-runs")
            self.assertEqual(dep["status"], "passed", dep.get("reason"))
            root = Path(dep["run_dir"])                       # the compiled olean lives in the run directory
            self.assertTrue((root / "QEDLeafDep.olean").is_file())
            digest, _ = digest_tree(root, include=is_dependency_artifact)
            files = {"Uses.lean": "import QEDLeafDep\ntheorem uses_dep : 1 + 2 = 2 + 1 := dep_add_comm 1 2\n"}
            good = extract(files, timeout=300, dependencies=[{"name": "QEDLeafDep", "root": str(root), "digest": digest}],
                           extra_names=["uses_dep"], run_root=tmp / "runs")
            self.assertEqual(good["status"], "passed", good.get("reason", "") + str(good.get("detail", ""))[:300])
            self.assertEqual(good["dependencies"][0]["digest"], digest)
            fact = next(f for f in good["facts"] if f["name"] == "uses_dep")
            self.assertEqual(fact["axioms"], [])
            bad = extract(files, timeout=300, dependencies=[{"name": "QEDLeafDep", "root": str(root), "digest": "0" * 64}],
                          extra_names=["uses_dep"], run_root=tmp / "runs")
            self.assertEqual(bad["status"], "inconclusive")
            self.assertIn("dependency digest mismatch", bad["reason"])
            none = extract(files, timeout=300, extra_names=["uses_dep"], run_root=tmp / "runs")   # without the dependency at all
            self.assertEqual(none["status"], "inconclusive")
            self.assertEqual(none["reason"], "Lean build failed")             # the import cannot be resolved


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class VacuityProbeLiveTests(unittest.TestCase):
    def test_contradictory_hypotheses_are_a_kernel_checked_finding(self):
        files = {"V.lean": ("theorem vac (n : Nat) (h1 : n < 3) (h2 : n > 5) : n = 100 := by omega\n"
                            "theorem fine (n : Nat) (h1 : n < 3) (h2 : 0 < n) : n < 10 := by omega\n")}
        with tempfile.TemporaryDirectory() as t:
            r = vacuity_probe(files, ["vac", "fine"], timeout=300, run_root=Path(t) / "runs")
        self.assertEqual(r["status"], "passed", r.get("reason", "") + str(r.get("detail", ""))[:500])
        vac, fine = r["results"]["vac"], r["results"]["fine"]
        self.assertTrue(vac["contradictory"])
        self.assertEqual(vac["severity"], "reviewer-required")
        self.assertFalse(fine["contradictory"])
        self.assertTrue(fine["baseline_provable"])
        self.assertIn("h2", fine["non_load_bearing"])       # n < 3 already gives n < 10
        self.assertEqual(fine["load_bearing"], 1)            # h1 cannot be dropped
        self.assertEqual(fine["vacuity_score"], 0.5)


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class ProtectedChecksLiveTests(unittest.TestCase):
    """statement-match / definition-hole / protected-audit on the vendored Quantum_QED certificate."""

    def _run(self, candidate_files: dict[str, str], out: Path, protected: Path | None = QUANTUM / "protected") -> dict:
        cand = out / "cand"
        for rel, text in candidate_files.items():
            (cand / rel).parent.mkdir(parents=True, exist_ok=True)
            (cand / rel).write_text(text, encoding="utf-8")
        return run_analysis(cand, QUANTUM / "qed-leaf-policy.json", out / "store", protected, local_trust=True)["report_doc"]

    def _checks(self, doc: dict, check: str) -> set[str]:
        return {c["status"] for c in doc["checks"] if c["check"] == check}

    def test_honest_candidate_passes_every_protected_checker(self):
        files = snapshot(QUANTUM / "candidate")
        with tempfile.TemporaryDirectory() as t:
            doc = self._run(files, Path(t))
        self.assertEqual(doc["status"], "passed", [c for c in doc["checks"] if c["status"] != "passed"])
        for check in ("statement-match", "definition-hole", "protected-audit", "vacuity-probe"):
            self.assertEqual(self._checks(doc, check), {"passed"}, check)
        self.assertEqual({r["status"] for r in doc["definitions"]}, {"passed"})
        self.assertGreaterEqual(len(doc["definitions"]), 6)

    def test_weakened_statement_is_caught_only_by_statement_match(self):
        files = snapshot(QUANTUM / "candidate")
        policy = json.loads((QUANTUM / "qed-leaf-policy.json").read_text(encoding="utf-8"))
        forged, missing = redteam.make_arm(files, policy["targets"][:1], "substitution")
        self.assertEqual(missing, [])
        with tempfile.TemporaryDirectory() as t:
            doc = self._run(forged, Path(t))
        self.assertEqual(doc["status"], "failed")
        failed = {c["check"] for c in doc["checks"] if c["status"] == "failed"}
        self.assertEqual(failed, {"statement-match"})      # sorry-free / axiom-policy are blind to it

    def test_changed_protected_definition_is_caught_by_definition_hole(self):
        files = snapshot(QUANTUM / "candidate")
        rel = next(iter(files))
        tampered = files[rel].replace("def safetyThresholdPpt : Nat := 20000000000", "def safetyThresholdPpt : Nat := 30000000000")
        self.assertNotEqual(tampered, files[rel])
        with tempfile.TemporaryDirectory() as t:
            doc = self._run({rel: tampered}, Path(t))
        self.assertEqual(doc["status"], "failed")
        failed = {c["check"] for c in doc["checks"] if c["status"] == "failed"}
        self.assertIn("definition-hole", failed)
        bad = [r for r in doc["definitions"] if r["status"] == "failed"]
        self.assertEqual({r["name"].split(".")[-1] for r in bad}, {"safetyThresholdPpt"})

    def test_protected_statement_built_on_sorry_is_refused(self):
        # a common benchmark layout: the *specification* depends on an unproved definition
        spec = {"S.lean": "def f : Nat := sorry\ntheorem T : f = f := sorry\n"}
        cand = {"S.lean": "def f : Nat := sorry\ntheorem T : f = f := rfl\n"}
        policy = {"schema": 2, "targets": ["T"], "definitions": [{"name": "f"}], "permitted_axioms": ["propext", "Quot.sound", "Classical.choice"],
                  "required_checkers": ["lean-build", "target-exists", "sorry-free", "statement-match", "definition-hole", "protected-audit"],
                  "protected": {"required": True}, "track": "completed-proof", "toolchain": TOOLCHAIN}
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            for name, files in (("spec", spec), ("cand", cand)):
                (tmp / name).mkdir(); (tmp / name / "S.lean").write_text(files["S.lean"], encoding="utf-8")
            (tmp / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
            doc = run_analysis(tmp / "cand", tmp / "policy.json", tmp / "store", tmp / "spec", local_trust=True)["report_doc"]
        self.assertEqual(doc["status"], "failed")
        audit = next(c for c in doc["checks"] if c["check"] == "protected-audit")
        self.assertEqual(audit["status"], "failed")
        self.assertIn("sorryAx", audit["evidence"]["type_axioms"])
        self.assertEqual(self._checks(doc, "statement-match"), {"passed"})   # the statement *matches*; it is just unsound
        self.assertIn("f", doc["protected_sorry_declarations"])


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class MutationLiveTests(unittest.TestCase):
    """Semantic mutation on the RQCERT certificate: the kernel's verdicts must match the arithmetic."""

    def test_kernel_classifies_mutants_exactly_as_the_arithmetic_dictates(self):
        from qed_leaf.advisor.mutation import run_semantic_mutation
        files = snapshot(QUANTUM / "candidate")
        ns = "RQCert.ReferenceCertificate."
        with tempfile.TemporaryDirectory() as t:
            r = run_semantic_mutation(files, ns + "policy_threshold", [ns + "logicalUpperBoundPpt", ns + "safetyThresholdPpt"],
                                      timeout=600, run_root=Path(t) / "runs")
        self.assertEqual(r["status"], "passed", r.get("reason", "") + str(r.get("detail", ""))[:500])
        verdict = {(m["definition"].split(".")[-1], m["operator"]): m["classification"] for m in r["mutants"]}
        # policy_threshold : logicalUpperBoundPpt (17e9) ≤ safetyThresholdPpt (20e9), proved by `decide`
        self.assertEqual(verdict[("logicalUpperBoundPpt", "nat literal ×2")], "killed")      # 34e9 ≤ 20e9 is false
        self.assertEqual(verdict[("logicalUpperBoundPpt", "nat literal +1")], "survived")    # 17e9+1 ≤ 20e9 still holds
        self.assertEqual(verdict[("safetyThresholdPpt", "nat literal →0")], "killed")        # 17e9 ≤ 0 is false
        self.assertEqual(verdict[("safetyThresholdPpt", "nat literal ×2")], "survived")      # 17e9 ≤ 40e9 still holds
        self.assertEqual(r["report"]["counts"]["invalid"], 0)
        self.assertEqual(r["report"]["severity"], "reviewer-required")                        # survivors exist


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class BatchLiveTests(unittest.TestCase):
    def test_batch_runs_every_candidate_against_a_shared_cache(self):
        files = snapshot(QUANTUM / "candidate")
        policy = json.loads((QUANTUM / "qed-leaf-policy.json").read_text(encoding="utf-8"))
        bad, _ = redteam.make_arm(files, policy["targets"], "sorry")
        with tempfile.TemporaryDirectory() as t:
            root = Path(t) / "cands"
            for name, fs in (("honest", files), ("sorried", bad)):
                for rel, text in fs.items():
                    (root / name / rel).parent.mkdir(parents=True, exist_ok=True)
                    (root / name / rel).write_text(text, encoding="utf-8")
            result = run_batch(root, QUANTUM / "qed-leaf-policy.json", Path(t) / "store", QUANTUM / "protected")
        self.assertEqual(result["counts"], {"passed": 1, "failed": 1, "inconclusive": 0})
        by_name = {r["candidate"]: r for r in result["rows"]}
        self.assertIn("sorry-free", by_name["sorried"]["failed_checks"])   # (axiom-policy trips too: sorryAx is an axiom)
        self.assertGreater(by_name["sorried"]["cache"]["hits"], 0)      # the shared protected build was reused


if __name__ == "__main__":
    unittest.main()
