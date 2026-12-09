"""Tier 0 / Tier 3 exit tests: cross-platform process layer, timeout provenance, snapshot rules,
policy schema 2, and the Windows job-object sandbox (Windows only).

Every test here runs a real child process; nothing is mocked.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from qed_leaf import proc as procutil
from qed_leaf import worker
from qed_leaf.gate.runner import Limits, SandboxSpec, run as gate_run
from qed_leaf.model import axiom_permitted, pattern_matches, policy_limits, validate_policy

PY = sys.executable
BUSY = "import time\nt=time.time()\nwhile time.time()-t<3: pass\n"
SLEEP = "import time\ntime.sleep(3)\n"


@unittest.skipIf(procutil.IS_WINDOWS, "per-child rusage is POSIX (wait4)")
class PerChildUsageTests(unittest.TestCase):
    """The runner polls. A child reaped by `poll()` must still hand over its own rusage: commit b68295f hooked
    `wait()` alone, and the CI stage profile of that commit showed every step with the cumulative children's maximum
    as its RSS."""
    BIG = "import time\nx = bytearray(120 * 1024 * 1024)\nx[::4096] = b'1' * len(x[::4096])\ntime.sleep(0.4)\n"
    SMALL = "import time\ntime.sleep(0.2)\n"

    def _poll_to_exit(self, code: str) -> procutil.ChildPopen:
        proc = procutil.ChildPopen([PY, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        while proc.poll() is None:
            time.sleep(0.02)
        return proc

    def test_a_child_reaped_by_poll_keeps_its_own_usage(self):
        big = self._poll_to_exit(self.BIG)
        self.assertIsNotNone(big.rusage)
        big_kb = procutil.child_cpu_seconds(big, (0.0, 0))[1]
        small = self._poll_to_exit(self.SMALL)
        self.assertIsNotNone(small.rusage)
        small_kb = procutil.child_cpu_seconds(small, (0.0, 0))[1]
        self.assertGreater(big_kb, 100 * 1024, "the 120 MB buffer was touched")
        self.assertLess(small_kb, big_kb // 2, "the second child's own peak, not the children's maximum so far")

    def test_the_gate_runner_records_the_steps_own_peak(self):
        with tempfile.TemporaryDirectory() as tmp:
            big = gate_run([PY, "-c", self.BIG], Path(tmp), Limits(wall_seconds=30), None, sandbox_required=False)
            small = gate_run([PY, "-c", self.SMALL], Path(tmp), Limits(wall_seconds=30), None, sandbox_required=False)
        self.assertEqual((big.exit_code, small.exit_code), (0, 0))
        self.assertGreater(big.max_rss_kb, 100 * 1024)
        self.assertLess(small.max_rss_kb, big.max_rss_kb // 2)


class TimeoutClassificationTests(unittest.TestCase):
    def test_classifier_boundaries(self):
        self.assertEqual(procutil.classify_timeout(0.0, 10.0), "starved-or-blocked")
        self.assertEqual(procutil.classify_timeout(9.0, 10.0), "compute-bound")
        self.assertEqual(procutil.classify_timeout(5.0, 10.0), "compute-bound")   # exactly the threshold
        self.assertEqual(procutil.classify_timeout(4.9, 10.0), "starved-or-blocked")

    def test_worker_run_classifies_a_busy_timeout_as_compute_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = worker.run([PY, "-c", BUSY], Path(tmp), dict(os.environ), timeout=1.0, retries_on_starved=0)
        self.assertEqual(row["reason"], "timeout")
        self.assertEqual(row["timeout_kind"], "compute-bound", row)
        self.assertGreater(row["cpu_seconds"], 0.3)
        self.assertEqual(row["attempts"], 1)

    def test_worker_run_classifies_a_sleeping_timeout_as_starved_and_retries_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            started = time.monotonic()
            row = worker.run([PY, "-c", SLEEP], Path(tmp), dict(os.environ), timeout=0.8, retries_on_starved=1)
            elapsed = time.monotonic() - started
        self.assertEqual(row["reason"], "timeout")
        self.assertEqual(row["timeout_kind"], "starved-or-blocked", row)
        self.assertEqual(row["attempts"], 2)          # one retry, then final
        self.assertLess(elapsed, 6.0)                 # the tree was killed both times, not left sleeping

    def test_worker_run_records_cpu_and_exit_code_of_a_normal_child(self):
        with tempfile.TemporaryDirectory() as tmp:
            row = worker.run([PY, "-c", "print('hi'); raise SystemExit(3)"], Path(tmp), dict(os.environ), timeout=30)
        self.assertEqual(row["returncode"], 3)
        self.assertIsNone(row["reason"])
        self.assertIn("hi", row["output"])
        self.assertGreaterEqual(row["cpu_seconds"], 0.0)

    def test_gate_runner_is_usable_off_posix_when_unsandboxed(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = gate_run([PY, "-c", "print('ok')"], Path(tmp), Limits(wall_seconds=30), None, sandbox_required=False)
        self.assertEqual(rec.exit_code, 0)
        self.assertIn("ok", rec.stdout)
        self.assertEqual(rec.isolation, "none")

    def test_gate_runner_timeout_is_classified_and_retried(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = gate_run([PY, "-c", SLEEP], Path(tmp), Limits(wall_seconds=0.7, retries_on_starved_timeout=1), None,
                           sandbox_required=False)
        self.assertEqual(rec.reason, "timeout")
        self.assertEqual(rec.timeout_kind, "starved-or-blocked")
        self.assertEqual(rec.attempts, 2)

    def test_gate_runner_refuses_unsandboxed_when_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = gate_run([PY, "-c", "print(1)"], Path(tmp), Limits(), None, sandbox_required=True)
        self.assertEqual(rec.reason, "sandbox-unavailable")


class SnapshotTests(unittest.TestCase):
    def _tree(self, tmp: Path) -> None:
        (tmp / "A.lean").write_text("theorem a : True := trivial\n", encoding="utf-8")
        (tmp / "sub").mkdir()
        (tmp / "sub" / "B.lean").write_text("theorem b : True := trivial\n", encoding="utf-8")
        (tmp / "README.md").write_text("hello\n", encoding="utf-8")
        (tmp / "__pycache__").mkdir()
        (tmp / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"\x00")

    def test_non_lean_files_are_ignored_and_listed_not_fatal(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t); self._tree(tmp)
            report = {}
            files = worker.snapshot(tmp, report=report)
        self.assertEqual(sorted(files), ["A.lean", "sub/B.lean"])
        self.assertEqual(sorted(report["ignored"]), ["README.md", "__pycache__/x.cpython-313.pyc"])

    def test_include_filter_restricts_the_snapshot(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t); self._tree(tmp)
            files = worker.snapshot(tmp, include=["sub/*.lean"])
        self.assertEqual(sorted(files), ["sub/B.lean"])

    def test_build_artifacts_are_refused(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t); self._tree(tmp)
            (tmp / "A.olean").write_bytes(b"\x00")
            with self.assertRaises(ValueError) as ctx:
                worker.snapshot(tmp)
        self.assertIn("build artifacts", str(ctx.exception))

    def test_limits_come_from_the_caller(self):
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t); self._tree(tmp)
            with self.assertRaises(ValueError):
                worker.snapshot(tmp, limits={"max_files": 1})
            files = worker.snapshot(tmp, limits={"max_files": 2, "max_source_bytes": 10_000})
        self.assertEqual(len(files), 2)

    def test_overlay_makes_shadowed_dependency_modules_visible(self):
        # a project's staged Proj/Problems/<id>/*.lean shadows the verified library's Proj/ tree, so
        # `import Proj.Lib...` could not be found
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            first, second, work = tmp / "dep1", tmp / "dep2", tmp / "work"
            for root, tag in ((first, b"first"), (second, b"second")):
                (root / "Proj" / "Lib").mkdir(parents=True)
                (root / "Proj" / "Lib" / "A.olean").write_bytes(tag)
            (first / "Proj" / "Lib" / "A.olean.private").write_bytes(b"p")
            (first / "Proj" / "Lib" / "A.olean.hash").write_text("h", encoding="utf-8")       # bookkeeping: not linked
            (first / "Proj" / "Problems" / "P1").mkdir(parents=True)
            (first / "Proj" / "Problems" / "P1" / "P1.olean").write_bytes(b"stale")          # in the snapshot: not linked
            (first / "Proj.olean").write_bytes(b"root")
            (first / "Mathlib").mkdir()
            (first / "Mathlib" / "M.olean").write_bytes(b"m")                                  # other namespace: not linked
            (work / "Proj" / "Problems" / "P1").mkdir(parents=True)
            snap = {"Proj/Problems/P1/P1.lean": "theorem t : True := trivial\n"}
            n = worker.overlay_shadowed(work, snap, [first, second])
            self.assertEqual(n, 3)
            self.assertEqual((work / "Proj" / "Lib" / "A.olean").read_bytes(), b"first")      # search-path order wins
            self.assertTrue((work / "Proj" / "Lib" / "A.olean.private").is_file())
            self.assertTrue((work / "Proj.olean").is_file())
            self.assertFalse((work / "Proj" / "Lib" / "A.olean.hash").exists())
            self.assertFalse((work / "Proj" / "Problems" / "P1" / "P1.olean").exists())
            self.assertFalse((work / "Mathlib").exists())

    def test_header_imports_are_read_from_the_source(self):
        src = ("/-! module doc\n   spanning lines -/\n-- a comment\nprelude\nimport A\nimport B.C D  -- trailing\n"
               "/- block -/ import E\n\ntheorem t : True := trivial\nimport NotAnImport\n")
        self.assertEqual(worker.header_imports(src), ["A", "B.C", "D", "E"])
        self.assertEqual(worker.header_imports("theorem t : True := trivial\n"), [])
        self.assertEqual(worker.header_imports(""), [])

    def test_toolchain_version_parsing(self):
        self.assertEqual(worker.toolchain_version("leanprover/lean4:v4.33.1"), "4.33.1")
        self.assertEqual(worker.toolchain_version("leanprover/lean4:v4.33.0-rc1"), "4.33.0-rc1")
        self.assertTrue(worker.version_matches("Lean (version 4.33.1, x86_64, commit abc, Release)", "leanprover/lean4:v4.33.1"))
        self.assertFalse(worker.version_matches("Lean (version 4.34.0, x86_64, commit abc, Release)", "leanprover/lean4:v4.33.1"))
        with self.assertRaises(ValueError):
            worker.toolchain_version("stable")


class PolicySchema2Tests(unittest.TestCase):
    def _base(self) -> dict:
        return {"schema": 2, "targets": ["t"], "permitted_axioms": ["propext"], "required_checkers": ["lean-build"],
                "track": "completed-proof", "toolchain": "leanprover/lean4:v4.33.0-rc1"}

    def test_v1_is_still_accepted_and_still_pinned_to_4_33_1(self):
        validate_policy({"schema": 1, "targets": ["t"], "permitted_axioms": [], "required_checkers": ["lean-build"],
                         "track": "completed-proof", "toolchain": "leanprover/lean4:v4.33.1"})
        with self.assertRaises(ValueError):
            validate_policy({"schema": 1, "targets": ["t"], "permitted_axioms": [], "required_checkers": ["lean-build"],
                             "track": "completed-proof", "toolchain": "leanprover/lean4:v4.34.0"})

    def test_v2_pins_any_release_and_carries_limits_dependencies_patterns(self):
        p = self._base()
        p["limits"] = {"max_files": 500, "max_source_bytes": 8 << 20, "jobs": 4}
        p["dependencies"] = [{"name": "mathlib", "root": "deps/mathlib/.lake/build/lib/lean", "digest": "a" * 64, "rev": "0df444a"}]
        p["permitted_axiom_patterns"] = [{"pattern": "{target}._native.bv_decide.*", "trust": "Lean compiler + LRAT checker"}]
        validate_policy(p)
        self.assertEqual(policy_limits(p)["max_files"], 500)
        self.assertEqual(policy_limits(p)["wall_seconds"], 300)   # default kept

    def test_v2_rejects_bad_shapes(self):
        for mutate, why in [
            (lambda p: p.__setitem__("toolchain", "stable"), "toolchain pin"),
            (lambda p: p.__setitem__("permitted_axioms", ["sorryAx"]), "sorryAx"),
            (lambda p: p.__setitem__("permitted_axiom_patterns", [{"pattern": "Lean.ofReduceBool", "trust": "x"}]), "unscoped pattern"),
            (lambda p: p.__setitem__("permitted_axiom_patterns", [{"pattern": "{target}.*.ax*", "trust": "x"}]), "two stars"),
            (lambda p: p.__setitem__("permitted_axiom_patterns", [{"pattern": "{target}.x", "trust": " "}]), "empty trust"),
            (lambda p: p.__setitem__("dependencies", [{"name": "m", "root": "r", "digest": "nothex"}]), "digest"),
            (lambda p: p.__setitem__("required_checkers", ["statement-match"]), "needs protected.required"),
            (lambda p: p.__setitem__("limits", {"jobs": 0}), "positive limits"),
            (lambda p: p.__setitem__("bogus", 1), "unknown field"),
        ]:
            p = self._base(); mutate(p)
            with self.assertRaises(ValueError, msg=why):
                validate_policy(p)

    def test_unicode_lean_names_are_valid_targets(self):
        # real theorem names with Greek letters or subscripts were rejected by an ASCII-only name rule
        for name in ("card_le_αβ", "foo₁'", "Nat.succ_le_iff", "decide_eq_true!", "ne_of_lt?",
                     "«weird name».x", "Example.ArithmeticCertificate.costTotal_le_limit"):
            p = self._base(); p["targets"] = [name]
            validate_policy(p)
        for bad in ("1abc", "a b", "a..b", "", ".a", "a."):
            p = self._base(); p["targets"] = [bad]
            with self.assertRaises(ValueError, msg=bad):
                validate_policy(p)

    def test_pattern_semantics_mirror_the_lean_policy(self):
        self.assertTrue(pattern_matches("p1", "{target}._native.bv_decide.*", "p1._native.bv_decide.ax_1_5"))
        self.assertFalse(pattern_matches("p1", "{target}._native.bv_decide.*", "p2._native.bv_decide.ax_1_5"))
        self.assertTrue(pattern_matches("p1", "{target}._native.bv_decide.ax_1_5", "p1._native.bv_decide.ax_1_5"))
        self.assertFalse(pattern_matches("p1", "{target}._native.bv_decide.ax_1_5", "p1._native.bv_decide.ax_1_6"))
        self.assertFalse(pattern_matches("p1", "sorryAx", "sorryAx"))
        self.assertFalse(pattern_matches("p1", "{target}.*", "sorryAx"))       # never below the target's namespace
        policy = self._base(); policy["permitted_axiom_patterns"] = [{"pattern": "{target}._native.*", "trust": "compiler"}]
        ok, entry = axiom_permitted(policy, "t", "t._native.native_decide.ax_1_1")
        self.assertTrue(ok); self.assertEqual(entry["trust"], "compiler")
        self.assertEqual(axiom_permitted(policy, "t", "propext"), (True, None))
        self.assertEqual(axiom_permitted(policy, "t", "Lean.ofReduceBool"), (False, None))


@unittest.skipUnless(sys.platform.startswith("win"), "Windows job objects")
class WindowsJobSandboxTests(unittest.TestCase):
    def test_probe_reports_the_weaker_isolation_class(self):
        from qed_leaf.sandbox import winjob
        info = winjob.probe()
        self.assertTrue(info["available"], info)
        self.assertFalse(info["network_restriction"])

    def _run(self, code: str, memory_mb: int = 512, wall: float = 30, env: dict | None = None):
        spec = SandboxSpec(readable=[], writable=[], executable=[], env=env or {}, mechanism="windows-job")
        with tempfile.TemporaryDirectory() as tmp:
            return gate_run([PY, "-c", code], Path(tmp), Limits(wall_seconds=wall, memory_mb=memory_mb), spec)

    def test_child_runs_inside_the_job_and_reports_isolation(self):
        rec = self._run("print('inside')")
        self.assertEqual(rec.exit_code, 0, rec.stderr)
        self.assertIn("inside", rec.stdout)
        self.assertEqual(rec.isolation, "windows-job")
        self.assertTrue(rec.sandboxed)

    def test_memory_limit_is_enforced(self):
        rec = self._run("x = bytearray(400 * 1024 * 1024); print(len(x))", memory_mb=128)
        self.assertNotEqual(rec.exit_code, 0)
        self.assertNotIn("419430400", rec.stdout)

    def test_environment_is_scrubbed_to_the_allow_list(self):
        os.environ["QEDLEAF_LEAK_TEST"] = "secret"
        try:
            rec = self._run("import os, json; print(json.dumps(sorted(os.environ)))", env={"QEDLEAF_KEEP": "1"})
        finally:
            os.environ.pop("QEDLEAF_LEAK_TEST", None)
        keys = json.loads(rec.stdout.strip().splitlines()[-1])
        self.assertIn("QEDLEAF_KEEP", keys)
        self.assertNotIn("QEDLEAF_LEAK_TEST", keys)

    def test_wall_clock_kill_takes_the_whole_tree(self):
        started = time.monotonic()
        rec = self._run("import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(20)'])\ntime.sleep(20)",
                        wall=1.0)
        self.assertEqual(rec.reason, "timeout")
        self.assertLess(time.monotonic() - started, 8.0)


if __name__ == "__main__":
    unittest.main()
