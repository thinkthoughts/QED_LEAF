"""M3 exit tests: backend selection and the same-schema / capability-absent rule."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qed_leaf.gate import profile as profile_mod
from qed_leaf.gate.backends import base, lake_paranoid, standalone

REPO = Path(__file__).resolve().parent.parent
PROTECTED = REPO / "protected"
PROFILE = PROTECTED / "profiles/lean-4.33.1-standalone.v2.json"
TOOLS = os.environ.get("QEDLEAF_TOOLS_DIR", "")


class _FakeManifest:
    def __init__(self, caps, have_exporter=True):
        self.capabilities = caps
        self._have = have_exporter

    def path(self, name):
        return "/x/lean4export" if (name == "lean4export" and self._have) else None


class _FakeGate:
    def __init__(self, caps, have_exporter=True):
        self.manifest = _FakeManifest(caps, have_exporter)
        self.profile = profile_mod.load(PROFILE)


class BackendSelectionTests(unittest.TestCase):
    def test_auto_picks_standalone_without_paranoid(self):
        g = _FakeGate({"lake_paranoid": False})
        self.assertIsInstance(base.select(g, "auto"), standalone.StandaloneBackend)
        self.assertIsInstance(base.select(g, None), standalone.StandaloneBackend)

    def test_auto_picks_paranoid_when_capable(self):
        g = _FakeGate({"lake_paranoid": True})
        self.assertIsInstance(base.select(g, None), lake_paranoid.LakeParanoidBackend)

    def test_override_is_honored(self):
        g = _FakeGate({"lake_paranoid": True})
        self.assertIsInstance(base.select(g, "standalone"), standalone.StandaloneBackend)
        g2 = _FakeGate({"lake_paranoid": False})
        self.assertIsInstance(base.select(g2, "lake-paranoid"), lake_paranoid.LakeParanoidBackend)

    def test_paranoid_unavailable_without_capability(self):
        g = _FakeGate({"lake_paranoid": False, "probed_with": "Lake 5.0.0"})
        ok, why = lake_paranoid.LakeParanoidBackend().available(g)
        self.assertFalse(ok)
        self.assertIn("paranoid", why)

    def test_standalone_unavailable_without_exporter(self):
        g = _FakeGate({"lake_paranoid": False}, have_exporter=False)
        ok, why = standalone.StandaloneBackend().available(g)
        self.assertFalse(ok)


def _run(candidate, backend):
    with tempfile.TemporaryDirectory() as out:
        proc = subprocess.run(
            [sys.executable, "-m", "qed_leaf", "verify", "--profile", "lean-4.33.1-standalone", "--protected", str(PROTECTED),
             "--candidate", str(candidate), "--output", out, "--tools-dir", TOOLS, "--backend", backend],
            capture_output=True, text=True, timeout=1200, env={**os.environ, "PYTHONPATH": str(REPO)})
        return json.loads(proc.stdout.strip().splitlines()[-1])


def _tools_ready():
    return bool(shutil.which("lean") and TOOLS and (Path(TOOLS) / "lean4export").exists())


@unittest.skipUnless(_tools_ready(), "needs pinned Lean + QEDLEAF_TOOLS_DIR")
class BackendEndToEndTests(unittest.TestCase):
    def test_standalone_passes_pilot(self):
        summary = _run(REPO / "examples/pilot-candidate", "standalone")
        self.assertEqual(summary["status"], "passed")

    def test_paranoid_absent_capability_is_inconclusive(self):
        # Lean 4.33.1 has no `lake comparator --paranoid`; requesting it must be
        # inconclusive, never a silent downgrade to standalone or a pass.
        summary = _run(REPO / "examples/pilot-candidate", "lake-paranoid")
        self.assertEqual(summary["status"], "inconclusive")


if __name__ == "__main__":
    unittest.main()
