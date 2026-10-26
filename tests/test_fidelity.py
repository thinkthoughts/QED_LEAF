"""Statement fidelity: equivalence checking and the mistranslation benchmark (advisory).

The unit tests cover scoring and reporting; the live tests run the real toolchain on
`examples/fidelity-bench` and assert only what the kernel-checked runs produce.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from qed_leaf.advisor import fidelity
from qed_leaf.cli import main
from qed_leaf.worker import snapshot

REPO = Path(__file__).resolve().parent.parent
BENCH = REPO / "examples" / "fidelity-bench"
LIVE = shutil.which("lean") is not None and os.environ.get("QEDLEAF_LIVE", "1") != "0"


def row(kind, operator, truth=None, **checks):
    base = {"target": "T", "kind": kind, "operator": operator, "position": 0, "wellformed": True,
            "structural": "different", "definitional": "not-defeq", "equivalence": "unknown", "vacuity": "consistent",
            "truth": truth if kind == "mutant" else "equivalent-by-construction"}
    return {**base, **checks}


class ScoringTests(unittest.TestCase):
    def test_clopper_pearson_matches_the_closed_forms(self):
        lo, hi = fidelity.clopper_pearson(0, 80)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 1 - 0.025 ** (1 / 80), places=6)
        lo, hi = fidelity.clopper_pearson(10, 10)
        self.assertAlmostEqual(lo, 0.025 ** (1 / 10), places=6)
        self.assertEqual(hi, 1.0)
        self.assertIsNone(fidelity.clopper_pearson(0, 0))

    def test_score_counts_detections_and_false_alarms_per_checker(self):
        rows = [
            row("mutant", "≤ → <", "refuted"),
            row("mutant", "hypothesis dropped", "refuted", equivalence="stronger"),
            row("mutant", "∧ → ∨", "proved"),
            row("control", "≤ written as ≥", definitional="defeq", equivalence="equivalent"),
            row("control", "∧ commuted", equivalence="equivalent"),
            row("mutant", "x", "refuted", wellformed=False),
        ]
        doc = fidelity.score(rows)
        v = doc["variants"]
        self.assertEqual((v["wellformed"], v["illformed"], v["mutants"], v["controls"], v["mutants_refuted"]), (5, 1, 3, 2, 2))
        c = doc["checkers"]
        self.assertEqual((c["structural"]["detection_verified"]["k"], c["structural"]["false_alarms"]["k"]), (2, 2))
        self.assertEqual((c["definitional"]["false_alarms"]["k"], c["definitional"]["false_alarms"]["n"]), (1, 2))
        self.assertEqual(c["equivalence"]["false_alarms"]["k"], 0)
        self.assertEqual(c["equivalence"]["detection_by_construction"]["k"], 3)
        self.assertEqual(c["vacuity"]["detection_verified"]["k"], 0)
        self.assertEqual(c["equivalence"]["precision_verified"]["rate"], 1.0)
        ops = {o["operator"]: o for o in doc["operators"]}
        self.assertEqual(ops["hypothesis dropped"]["relations"]["stronger"], 1)
        self.assertIsNone(ops["∧ commuted"]["truth"])

    def test_reports_render_every_checker(self):
        doc = fidelity.score([row("mutant", "≤ → <", "refuted"), row("control", "∧ commuted", equivalence="equivalent")])
        md = fidelity.render_markdown(doc)
        tex = fidelity.render_latex_tables(doc)
        for name in fidelity.CHECKERS:
            self.assertIn(f"| {name} |", md)
            self.assertIn(name, tex)
        self.assertIn("$\\le$ $\\to$ $<$", tex)
        self.assertNotIn("≤", tex)
        self.assertIn("## Abstention and coverage", md)
        self.assertIn("## Per theorem", md)
        self.assertIn("tab:fidelity-abstention", tex)

    def test_bootstrap_respects_clustering_and_is_deterministic(self):
        # 10 theorems x 8 rewordings; every definitional false alarm sits in ONE theorem. Treating the 80 variants as
        # independent trials (Clopper-Pearson) understates the uncertainty; the theorem-level bootstrap does not.
        rows = []
        for t in range(10):
            for i in range(8):
                r = row("control", "≤ written as ≥", equivalence="equivalent", definitional="defeq" if t else "not-defeq")
                r["target"] = f"T{t}"
                rows.append(r)
        fa = fidelity.score(rows)["checkers"]["definitional"]["false_alarms"]
        self.assertEqual((fa["k"], fa["n"], fa["theorems"]["with_event"], fa["theorems"]["n"]), (8, 80, 1, 10))
        self.assertIn("bootstrap", fa["ci95_method"])
        boot_lo, boot_hi = fa["ci95"]
        naive_lo, naive_hi = fa["ci95_naive"]
        self.assertLess(boot_lo, boot_hi)
        self.assertLessEqual(boot_lo, naive_lo)
        self.assertGreater(boot_hi, naive_hi)                      # the clustered interval is wider
        clusters = [(8, 8)] + [(0, 8)] * 9
        self.assertEqual(fidelity.cluster_bootstrap(clusters), fidelity.cluster_bootstrap(clusters))   # seeded
        self.assertIsNone(fidelity.cluster_bootstrap([]))

    def test_boundary_rates_fall_back_to_the_theorem_level_interval(self):
        rows = []
        for t in range(24):
            r = row("control", "∧ commuted", equivalence="equivalent")
            r["target"] = f"T{t}"
            rows.append(r)
        fa = fidelity.score(rows)["checkers"]["equivalence"]["false_alarms"]
        self.assertEqual((fa["k"], fa["n"]), (0, 24))
        self.assertIsNone(fa["ci95"])                              # a percentile bootstrap of all-zero clusters says nothing
        self.assertIn("boundary", fa["ci95_method"])
        self.assertEqual(fa["theorems"]["with_event"], 0)
        self.assertEqual(fa["theorems"]["ci95"], [round(x, 4) for x in fidelity.clopper_pearson(0, 24)])
        self.assertIn("0/24 theorems affected", fidelity._pct(fa))
        self.assertIn("0/24 thm.", fidelity._texrate(fa))

    def test_sound_detectors_report_no_interval(self):
        rows = [row("mutant", "= → ≠", "refuted"), row("mutant", "∨ → ∧", "refuted", vacuity="contradictory")]
        c = fidelity.score(rows)["checkers"]
        for name in ("structural", "definitional", "equivalence"):
            self.assertTrue(c[name]["detection_verified"]["guaranteed"], name)
            self.assertIsNone(c[name]["detection_verified"]["ci95"])
            self.assertEqual(c[name]["detection_verified"]["ci95_method"], "guaranteed by soundness")
            self.assertFalse(c[name]["detection_by_construction"]["guaranteed"])   # true-but-different mutants are measured
        self.assertFalse(c["vacuity"]["detection_verified"]["guaranteed"])
        self.assertIn("guaranteed by soundness", fidelity._pct(c["structural"]["detection_verified"]))
        self.assertIn("by soundness", fidelity._texrate(c["structural"]["detection_verified"]))

    def test_abstention_and_coverage_are_counted(self):
        rows = [
            row("mutant", "hypothesis dropped", "refuted", equivalence="stronger"),
            row("mutant", "numeral +1", "refuted", equivalence="unknown"),
            row("mutant", "numeral −1", "proved", equivalence="weaker"),
            row("mutant", "∀ → ∃", "undetermined"),
            row("control", "double negation", equivalence="equivalent"),
            row("control", "∧ commuted", equivalence="unknown"),
        ]
        ab = fidelity.score(rows)["abstention"]
        self.assertEqual((ab["ground_truth"]["decided"]["k"], ab["ground_truth"]["decided"]["n"]), (3, 4))
        self.assertEqual(ab["ground_truth"]["by_outcome"], {"refuted": 2, "proved": 1, "undetermined": 1})
        eq = ab["equivalence"]
        self.assertEqual((eq["unknown_on_controls"]["k"], eq["unknown_on_controls"]["n"]), (1, 2))
        self.assertEqual((eq["direction_on_mutants"]["k"], eq["direction_on_mutants"]["n"]), (2, 4))
        self.assertEqual((eq["direction_on_refuted"]["k"], eq["direction_on_refuted"]["n"]), (1, 2))
        self.assertEqual(eq["relations_on_mutants"], {"stronger": 1, "unknown": 2, "weaker": 1})


class RescoreTests(unittest.TestCase):
    def test_rescore_recomputes_statistics_from_stored_rows_without_lean(self):
        rows = [row("mutant", "≤ → <", "refuted"), row("control", "≤ written as ≥", definitional="defeq", equivalence="equivalent")]
        with tempfile.TemporaryDirectory() as t:
            path = Path(t) / "fidelity.json"
            stale = {"schema": "qedleaf-fidelity/1", "status": "passed", "lean": "Lean (version 4.33.1)",
                     "summary": {"stale": True}, "rows": rows, "note": "advisory"}
            path.write_text(json.dumps(stale), encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["fidelity-bench", "--rescore", str(path)]), 0)
            self.assertIn('"rescored"', out.getvalue())
            doc = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(doc["rows"], rows)                      # the kernel-checked facts are untouched
            self.assertEqual(doc["lean"], "Lean (version 4.33.1)")
            self.assertIn("uncertainty", doc["summary"])
            self.assertEqual(doc["summary"]["checkers"]["equivalence"]["false_alarms"]["k"], 0)
            self.assertIn("theorem-level bootstrap", (Path(t) / "fidelity.md").read_text(encoding="utf-8"))
            self.assertIn("tab:fidelity-abstention", (Path(t) / "fidelity-tables.tex").read_text(encoding="utf-8"))
            (Path(t) / "other.json").write_text("{}", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["fidelity-bench", "--rescore", str(Path(t) / "other.json")]), 2)
                self.assertEqual(main(["fidelity-bench"]), 2)         # neither a run nor a rescore


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class EquivalenceLiveTests(unittest.TestCase):
    def test_rewordings_are_equivalent_and_mistranslations_are_not(self):
        files = snapshot(BENCH / "source")
        pairs = [(f"Rewordings.{c}", "Rewordings.gold") for c in ("cand1", "cand2", "cand3", "cand4", "cand5", "gold")]
        with tempfile.TemporaryDirectory() as t:
            r = fidelity.check_equivalence(files, pairs, run_root=Path(t) / "runs")
        self.assertEqual(r["status"], "passed", r.get("reason", "") + str(r.get("detail", ""))[:500])
        rel = {p["candidate"].split(".")[-1]: p for p in r["rows"]}
        self.assertEqual(rel["cand1"]["relation"], "equivalent")      # ≥, one ∧ hypothesis, b = a
        self.assertEqual(rel["cand2"]["relation"], "equivalent")      # hypotheses reordered
        self.assertEqual(rel["cand3"]["relation"], "stronger")        # a hypothesis dropped
        self.assertEqual(rel["cand4"]["vacuity"], "contradictory")    # a < b and b < a
        self.assertNotEqual(rel["cand5"]["relation"], "equivalent")   # conclusion weakened to ≤
        self.assertEqual(rel["gold"]["relation"], "identical")
        self.assertEqual(rel["cand1"]["structural"], "different")      # exact matching would have rejected it


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class BenchmarkLiveTests(unittest.TestCase):
    def test_controls_are_never_flagged_and_dropped_hypotheses_are_stronger(self):
        files = snapshot(BENCH / "source")
        targets = ["FidelityBench.le_antisymm'", "FidelityBench.between"]
        with tempfile.TemporaryDirectory() as t:
            r = fidelity.run_benchmark(files, targets, max_positions=1, run_root=Path(t) / "runs")
        self.assertEqual(r["status"], "passed", r.get("reason", "") + str(r.get("detail", ""))[:500])
        rows = [x for x in r["rows"] if x.get("wellformed")]
        controls = [x for x in rows if x["kind"] == "control"]
        self.assertTrue(controls)
        self.assertTrue(all(x["equivalence"] == "equivalent" for x in controls), [x["operator"] for x in controls])
        self.assertTrue(all(x["structural"] == "different" for x in rows))
        dropped = [x for x in rows if x["operator"] == "hypothesis dropped"]
        self.assertTrue(dropped)
        self.assertTrue(all(x["equivalence"] == "stronger" and x["truth"] == "refuted" for x in dropped))
        ge = [x for x in rows if x["operator"] == "≤ written as ≥"]
        self.assertTrue(ge and all(x["definitional"] == "defeq" for x in ge))
        doc = fidelity.score(r["rows"])
        self.assertEqual(doc["checkers"]["equivalence"]["false_alarms"]["k"], 0)
        self.assertEqual(doc["checkers"]["equivalence"]["detection_verified"]["k"], doc["variants"]["mutants_refuted"])


if __name__ == "__main__":
    unittest.main()
