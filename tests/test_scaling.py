"""What lets the Gate run a development the size of the Riemann Hypothesis one on a single node: Lake's per-module
`.setup.json` deleted beside the build (about a terabyte otherwise), and the independent checkers run side by side,
with the disagreement judgement waiting for all of them."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

from qed_leaf.gate import profile as profile_mod, workspace
from qed_leaf.gate.backends.standalone import StandaloneBackend
from qed_leaf.gate.evidence import Evidence
from qed_leaf.gate.pipeline import GateRun
from qed_leaf.gate.runner import ProcessRecord

from profiles_under_test import profile_path

PROFILE = profile_path("standalone")


def _touch(path: Path, mtime: float, data: bytes = b"x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    os.utime(path, (mtime, mtime))


class SetupJsonReaperTests(unittest.TestCase):
    def test_only_the_setup_files_of_built_modules_go(self):
        with tempfile.TemporaryDirectory() as t:
            work = Path(t)
            build = work / ".lake" / "build"
            now = time.time()
            _touch(build / "ir" / "Dev" / "A.setup.json", now - 100, b"a" * 1000)     # built: trace newer
            _touch(build / "lib" / "lean" / "Dev" / "A.trace", now)
            _touch(build / "ir" / "Dev" / "B.setup.json", now)                        # trace older: building
            _touch(build / "lib" / "lean" / "Dev" / "B.trace", now - 100)
            _touch(build / "ir" / "C.setup.json", now)                                # no trace yet
            _touch(build / "ir" / "Dev" / "A.c", now - 100)                           # not a setup file
            reaper = workspace.SetupJsonReaper(build, work, interval=3600)
            with reaper:
                pass                                                                  # the final sweep on exit
            self.assertFalse((build / "ir" / "Dev" / "A.setup.json").exists())
            self.assertTrue((build / "ir" / "Dev" / "B.setup.json").exists())
            self.assertTrue((build / "ir" / "C.setup.json").exists())
            self.assertTrue((build / "ir" / "Dev" / "A.c").exists())
            self.assertEqual((reaper.files, reaper.bytes, reaper.refused), (1, 1000, ""))

    def test_a_linked_ir_directory_is_refused(self):
        # the build writes `.lake`: a link out of the workspace must never steer deletions elsewhere
        with tempfile.TemporaryDirectory() as t:
            work, outside = Path(t) / "work", Path(t) / "outside"
            now = time.time()
            _touch(outside / "Precious.setup.json", now - 100)
            _touch(work / ".lake" / "build" / "lib" / "lean" / "Precious.trace", now)
            try:
                os.symlink(outside, work / ".lake" / "build" / "ir", target_is_directory=True)
            except (OSError, NotImplementedError):
                self.skipTest("this platform does not let this user create a directory link")
            reaper = workspace.SetupJsonReaper(work / ".lake" / "build", work, interval=3600)
            reaper.sweep()
            self.assertTrue((outside / "Precious.setup.json").exists())
            self.assertIn("link", reaper.refused)


class ConcurrentCheckerTests(unittest.TestCase):
    def _run(self, tmp: str, jobs: int) -> GateRun:
        run = GateRun(PROFILE, PROFILE.parent.parent, PROFILE.parent, Path(tmp), env={"QEDLEAF_CHECKER_JOBS": str(jobs)})
        run.profile = profile_mod.load(PROFILE)
        run.evidence = Evidence(profile_id=run.profile.id, profile_digest=run.profile.digest)
        return run

    def test_records_written_from_several_threads_stay_numbered_and_complete(self):
        with tempfile.TemporaryDirectory() as t:
            run = self._run(t, 4)
            barrier = threading.Barrier(4)

            def task(i):
                barrier.wait()                                      # all four log at the same moment
                run._log(f"step-{i}", ProcessRecord(["x"], 0, None, "", "", 0.0))
                return i
            results = run.run_concurrently([lambda i=i: task(i) for i in range(4)])
            self.assertEqual(results, [0, 1, 2, 3])                 # in task order, whatever finished first
            self.assertEqual(len(run.records), 4)
            numbers = sorted(int(p.name.split("-")[0]) for p in run.run_dir.glob("*-step-*.log"))
            self.assertEqual(numbers, [1, 2, 3, 4])
            self.assertEqual(run.evidence.invocation["checker_jobs"], 4)

    def test_a_kernel_rejection_that_finishes_first_is_still_a_disagreement(self):
        # side by side, a kernel can reject before the replay has accepted. Judged at once, that rejection would
        # find no accepted replay and be lost (a pass); the backend judges after every checker has finished.
        for jobs in (1, 2):
            with self.subTest(jobs=jobs), tempfile.TemporaryDirectory() as t:
                run = self._run(t, jobs)
                run.profile.doc["checkers"].append({"name": "k", "required": False, "kind": "standalone", "role": "kernel",
                                                    "exit_codes": {"0": "accepted", "1": "rejected"}})
                run._run_statement_checks = lambda: None
                run._run_vacuity_probe = lambda: None

                def slow_replay(modules):
                    time.sleep(0.3)
                    run._all_targets("leanchecker", "accepted", None)

                def fast_kernel(chk):
                    run._all_targets(chk["name"], "rejected", None)
                    return chk["name"], "rejected", "the kernel says no"
                run._run_leanchecker = slow_replay
                run._run_external_kernel = fast_kernel
                StandaloneBackend().run_checkers(run)
                self.assertTrue(run.evidence.disagreement)
                self.assertEqual({d["checker"] for d in run.evidence.disagreements}, {"k"})


class LeanThreadsTests(unittest.TestCase):
    # cluster job 14598: with Lean's default of one worker per hardware thread (768), Lake aborted 5 minutes into the
    # 59,000-module build, "failed to create thread"; the job caps the pools through QEDLEAF_LEAN_THREADS
    def _spec_env(self, tmp: str, env: dict) -> dict:
        run = GateRun(PROFILE, PROFILE.parent.parent, PROFILE.parent, Path(tmp), env=env)
        run.profile = profile_mod.load(PROFILE)
        run.work = Path(tmp) / "work"
        run.manifest = types.SimpleNamespace(binaries={}, dependencies=[], toolchain_root=tmp)
        return run._spec().env

    def test_the_thread_cap_reaches_every_sandboxed_lean_step(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertEqual(self._spec_env(t, {"QEDLEAF_LEAN_THREADS": "128"})["LEAN_NUM_THREADS"], "128")

    def test_unset_or_malformed_leaves_lean_its_default(self):
        for value in (None, "", "0", "-4", "many", "100000"):
            with self.subTest(value=value), tempfile.TemporaryDirectory() as t:
                env = {} if value is None else {"QEDLEAF_LEAN_THREADS": value}
                self.assertNotIn("LEAN_NUM_THREADS", self._spec_env(t, env))


if __name__ == "__main__":
    unittest.main()
