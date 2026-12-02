"""The per-module replay with its own memory limit, a retry for a killed process, and the fallback to the exported view
of a module's imports (pipeline._run_replay, replay_fallback_plan, replay_verdict).

Six modules of the Riemann Hypothesis development could not be replayed against the private view of their imports
within 1.25 TB (jobs 17841-17846) and were accepted in minutes against the exported view, the one their compiler had
checked them against (job 17878). With `fallback_level: exported` on the leanchecker row, one run does both and says
in its facts which modules were judged in which view."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from qed_leaf.gate import pipeline
from qed_leaf.gate.evidence import Evidence
from qed_leaf.gate.runner import Limits, ProcessRecord

MEMORY_EXCEEDED = "while replaying declaration 'X.y':\n(kernel) excessive memory consumption detected"
CLOSURE = ["A", "B", "C", "D", "E", "F"]


def report(modules: list[str], resources=(), rejected=(), errors=()) -> dict:
    checked = len(modules) - len(resources) - len(rejected) - len(errors)
    return {"modules": len(modules), "checked": checked, "constants": 10 * checked,
            "rejected": [{"module": m, "error": "type mismatch"} for m in rejected],
            "resources": [{"module": m, "error": MEMORY_EXCEEDED} for m in resources],
            "errors": [{"module": m, "error": "object file missing"} for m in errors],
            "level": "private", "not_module_system": 0}


def _gate(tmp: Path) -> pipeline.GateRun:
    g = pipeline.GateRun.__new__(pipeline.GateRun)
    g.run_dir = tmp / "run"
    g.work = g.run_dir / "work"
    (g.work / ".lake").mkdir(parents=True)
    g.toolchain_bin = str(tmp / "tb")
    g.limits = Limits(wall_seconds=100, memory_mb=4096, output_bytes=16 * 1024 * 1024)
    g.evidence = Evidence(profile_id="p", profile_digest="d")
    g.records = []
    g._lock = threading.RLock()
    g.started = datetime.now(timezone.utc)
    g.invocation = "abc"
    g.env = {}
    g.lean_threads = None
    return g


class ReplayRunTests(unittest.TestCase):
    def _run(self, chk: dict, outcomes: dict, closure=CLOSURE):
        """``outcomes``: (step, level) -> (exit code, report or None); a step not listed accepts every module it is
        given. Returns the recorded row and every process the fake runner saw."""
        seen = []

        def fake_run(command, cwd, limits, spec, **kwargs):
            args_file = spec["QEDLEAF_REPLAY_ARGS"]
            step = args_file.removeprefix("qedleaf-").removesuffix(".json")
            args = json.loads((cwd / args_file).read_text())
            level = spec["QEDLEAF_REPLAY_LEVEL"]
            seen.append({"step": step, "level": level, "modules": args.get("modules"), "memory_mb": limits.memory_mb,
                         "command_M": command[command.index("-M") + 1]})
            if "closure_of" in args:
                out = {"closure": closure}
                code = 0
            else:
                code, out = outcomes.get((step, level), (0, report(args["modules"])))
            progress = cwd / spec["QEDLEAF_REPLAY_PROGRESS"]
            progress.parent.mkdir(parents=True, exist_ok=True)
            if "modules" in args:
                done = args["modules"] if out else args["modules"][:1]
                progress.write_text("".join(f"QED_LEAF_REPLAY_PROGRESS done {i + 1}/{len(args['modules'])} {m} constants=10 peak_kb=5\n"
                                            for i, m in enumerate(done))
                                    + ("" if out else f"QED_LEAF_REPLAY_PROGRESS start 2/{len(args['modules'])} {args['modules'][1]}\n"))
            stdout = "QED_LEAF_REPLAY=" + json.dumps(out) + "\n" if out is not None else ""
            return ProcessRecord(command, code, None, stdout, "", 5.0, max_rss_kb=100, cpu_seconds=1.0)

        rows = []
        with tempfile.TemporaryDirectory() as tmp:
            g = _gate(Path(tmp))
            with mock.patch.object(pipeline, "run", fake_run), \
                 mock.patch.object(pipeline.GateRun, "_install_adapter", lambda self, *a, **k: True), \
                 mock.patch.object(pipeline.GateRun, "_spec", lambda self, env=None, **k: env), \
                 mock.patch.object(pipeline.GateRun, "_all_targets", lambda self, *a, **k: rows.append((a, k))):
                g._run_replay(chk, ["Main"])
            kept = sorted(p.name for p in g.run_dir.glob("*.progress"))
            facts = g.evidence.invocation["replay"]
        (checker, state, _rec, _binary), kw = rows[-1]
        return {"state": state, "diagnostic": kw["diagnostic"], "facts": facts, "seen": seen, "progress_files": kept}

    def test_a_module_the_kernel_gave_up_on_is_replayed_against_the_exported_view_and_the_row_says_so(self):
        r = self._run({"mode": "per-module", "jobs": 2, "memory_mb": 131072, "fallback_level": "exported"},
                      {("replay-000", "private"): (0, report(["A", "C", "E"], resources=["C"]))})
        self.assertEqual(r["state"], "accepted", r["diagnostic"])
        self.assertIn("exported view (C)", r["diagnostic"])
        self.assertEqual(r["facts"]["views"], {"private": 5, "exported": 1})
        self.assertEqual(r["facts"]["fallback"]["modules"], ["C"])
        self.assertEqual(r["facts"]["fallback_level"], "exported")
        self.assertEqual(r["facts"]["declarations"], 60)
        steps = [(s["step"], s["level"], tuple(s["modules"] or ())) for s in r["seen"]]
        self.assertEqual(steps[0], ("replay-closure", "private", ()))
        self.assertEqual(sorted(steps[1:3]), [("replay-000", "private", ("A", "C", "E")), ("replay-001", "private", ("B", "D", "F"))],
                         "the shards run side by side, in either order")
        self.assertEqual(steps[3:], [("replay-fallback-000", "exported", ("C",))], "the fallback runs after them")
        self.assertTrue(all(s["memory_mb"] == 131072 and s["command_M"] == "131072" for s in r["seen"]),
                        "the row's own limit reaches lean -M and the runner")
        self.assertEqual(r["facts"]["memory_mb"], 131072)
        self.assertIn("replay-fallback-000.progress", r["progress_files"])

    def test_without_a_fallback_level_the_row_stays_oom_as_before(self):
        r = self._run({"mode": "per-module", "jobs": 2},
                      {("replay-000", "private"): (0, report(["A", "C", "E"], resources=["C"]))})
        self.assertEqual(r["state"], "oom")
        self.assertNotIn("fallback", r["facts"])
        self.assertFalse(any(s["level"] == "exported" for s in r["seen"]))
        self.assertTrue(all(s["memory_mb"] == 4096 for s in r["seen"]), "the profile's limit when the row names none")

    def test_a_rejection_in_the_fallback_view_rejects_the_row(self):
        r = self._run({"mode": "per-module", "jobs": 2, "fallback_level": "exported"},
                      {("replay-000", "private"): (0, report(["A", "C", "E"], resources=["C"])),
                       ("replay-fallback-000", "exported"): (0, report(["C"], rejected=["C"]))})
        self.assertEqual(r["state"], "rejected")
        self.assertIn("C", r["diagnostic"])

    def test_a_module_the_kernel_gives_up_on_in_both_views_leaves_the_row_oom(self):
        r = self._run({"mode": "per-module", "jobs": 2, "fallback_level": "exported"},
                      {("replay-000", "private"): (0, report(["A", "C", "E"], resources=["C"])),
                       ("replay-fallback-000", "exported"): (0, report(["C"], resources=["C"]))})
        self.assertEqual(r["state"], "oom")
        self.assertIn("exported view too", r["diagnostic"])

    def test_a_killed_process_is_retried_once_whole(self):
        r = self._run({"mode": "per-module", "jobs": 2, "fallback_level": "exported"},
                      {("replay-001", "private"): (137, None)})
        self.assertEqual(r["state"], "accepted", r["diagnostic"])
        self.assertEqual(r["facts"]["retried"], ["replay-001"])
        steps = [s["step"] for s in r["seen"]]
        self.assertEqual((steps[0], sorted(steps[1:3]), steps[3:]),
                         ("replay-closure", ["replay-000", "replay-001"], ["replay-001-retry"]))
        self.assertIn("replay-001", r["facts"]["last_progress"], "the module the killed process was on is kept")
        self.assertNotIn("replay-001-retry", r["facts"]["last_progress"])

    def test_a_process_killed_twice_is_the_rows_state(self):
        r = self._run({"mode": "per-module", "jobs": 2, "fallback_level": "exported"},
                      {("replay-001", "private"): (137, None), ("replay-001-retry", "private"): (137, None)})
        self.assertEqual(r["state"], "oom")
        self.assertEqual(r["facts"]["failed_processes"], [1])
        self.assertFalse(any(s["level"] == "exported" for s in r["seen"]), "no fallback for a process that never reported")


class PlanAndVerdictTests(unittest.TestCase):
    def test_the_plan_is_the_resource_modules_once_each_in_report_order(self):
        shards = [(None, report(["A", "C"], resources=["C"])), (None, report(["B", "D"], resources=["D", "B"], rejected=[])),
                  (None, None), (None, report(["E"], errors=["E"]))]
        shards[1][1]["resources"].append({"module": "C", "error": MEMORY_EXCEEDED})
        self.assertEqual(pipeline.replay_fallback_plan(shards), ["C", "D", "B"])

    def test_a_rejected_module_is_never_planned(self):
        self.assertEqual(pipeline.replay_fallback_plan([(None, report(["A"], rejected=["A"]))]), [])

    def test_a_fallback_that_covers_less_than_the_plan_is_a_crash(self):
        shards = [(None, report(["A", "C", "E"], resources=["C", "E"]))]
        fallback = ("exported", ["C", "E"], [(None, report(["C"]))])
        state, diagnostic, facts = pipeline.replay_verdict(3, shards, fallback)
        self.assertEqual(state, "crash")
        self.assertIn("1 of the 2 fallback modules", diagnostic)
        self.assertEqual(facts["views"], {"private": 1, "exported": 1})

    def test_a_primary_rejection_wins_over_an_accepted_fallback(self):
        shards = [(None, report(["A", "C"], resources=["C"])), (None, report(["B"], rejected=["B"]))]
        state, _, facts = pipeline.replay_verdict(3, shards, ("exported", ["C"], [(None, report(["C"]))]))
        self.assertEqual(state, "rejected")
        self.assertEqual([r["module"] for r in facts["rejected"]], ["B"])

    def test_resources_outside_the_plan_still_leave_the_row_oom(self):
        shards = [(None, report(["A", "C", "E"], resources=["C", "E"]))]
        state, diagnostic, _ = pipeline.replay_verdict(3, shards, ("exported", ["C"], [(None, report(["C"]))]))
        self.assertEqual(state, "oom")
        self.assertIn("E", diagnostic)


if __name__ == "__main__":
    unittest.main()
