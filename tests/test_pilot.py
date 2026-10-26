"""M0 exit tests: the analyzer pilot and the Lake pilot pass on the pinned Lean.

These tests need `lean`/`lake` from the pinned toolchain on PATH. When they
are absent the tests are *skipped with an explicit reason* rather than
silently passing, so a green run without Lean is visibly not a pilot pass.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PILOT_LAKE = REPO / "examples" / "pilot-lake"
TOOLCHAIN_LINE = (REPO / "lean-toolchain").read_text(encoding="utf-8").strip()


def lean_available() -> str | None:
    lean = shutil.which("lean")
    if not lean:
        return None
    out = subprocess.run([lean, "--version"], capture_output=True, text=True, timeout=60).stdout
    version = TOOLCHAIN_LINE.rsplit(":v", 1)[-1]
    return lean if f"version {version}," in out else None


@unittest.skipUnless(lean_available(), f"pinned Lean ({TOOLCHAIN_LINE}) not on PATH; pilot NOT exercised")
class PilotTests(unittest.TestCase):
    def test_analyzer_pilot_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                [sys.executable, "-m", "qed_leaf", "analyze", "--source", str(REPO / "examples/pilot/source"),
                 "--policy", str(REPO / "examples/pilot/qed-leaf-policy.json"), "--output", tmp,
                 "--local-trust", "--timeout", "300"],
                cwd=tmp, capture_output=True, text=True, timeout=900,
                env={**os.environ, "PYTHONPATH": str(REPO)})
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            summary = json.loads(result.stdout.strip().splitlines()[-1])
            self.assertEqual(summary["status"], "passed")
            report = json.loads(Path(summary["path"]).read_text(encoding="utf-8"))
            self.assertEqual(report["formal_verification"], "passed")
            self.assertEqual(report["mathematical_fidelity"], "review-pending")

    def test_lake_pilot_builds_and_replays(self):
        lake = shutil.which("lake")
        self.assertIsNotNone(lake, "lake missing although lean is present")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "pilot-lake"
            shutil.copytree(PILOT_LAKE, work, ignore=shutil.ignore_patterns(".lake"))
            build = subprocess.run([lake, "build"], cwd=work, capture_output=True, text=True, timeout=900)
            self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
            for module in ("Challenge", "Solution"):
                self.assertTrue((work / ".lake/build/lib/lean" / f"{module}.olean").is_file())
            # The toolchain-bundled checker replays the candidate into a fresh
            # environment; a nonzero exit here would mean the kernel rejects it.
            replay = subprocess.run([lake, "env", "leanchecker", "--fresh", "Solution"], cwd=work,
                                    capture_output=True, text=True, timeout=900)
            self.assertEqual(replay.returncode, 0, replay.stdout + replay.stderr)


if __name__ == "__main__":
    unittest.main()
