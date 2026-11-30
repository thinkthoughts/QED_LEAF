"""M3 exit tests: backend selection and the same-schema / capability-absent rule."""
from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from profiles_under_test import bundled, exporter_ready, profile_id, profile_path
from qed_leaf.gate import profile as profile_mod
from qed_leaf.gate.backends import base, lake_paranoid, standalone

REPO = Path(__file__).resolve().parent.parent
PROTECTED = REPO / "protected"
PROFILE = profile_path("standalone")
TOOLS = os.environ.get("QEDLEAF_TOOLS_DIR", "")
PARANOID_ROW = {"name": "lake-paranoid", "required": True, "kind": "lake", "args": ["--paranoid", "--inadvisably-no-sandbox"],
                "exit_codes": {"0": "accepted", "1": "rejected", "2": "crash"}}


class _FakeManifest:
    def __init__(self, caps, have_exporter=True):
        self.capabilities = caps
        self._have = have_exporter

    def path(self, name):
        return f"/x/{name}" if (name in ("lean4export", "leanexport") and self._have) else None


class _FakeGate:
    def __init__(self, caps, have_exporter=True, paranoid_row=False):
        self.manifest = _FakeManifest(caps, have_exporter)
        doc = profile_mod.load(PROFILE).doc
        if paranoid_row:
            doc = copy.deepcopy(doc)
            doc["checkers"].append(PARANOID_ROW)
        self.profile = profile_mod.Profile(doc)


class BackendSelectionTests(unittest.TestCase):
    def test_auto_picks_standalone_without_paranoid(self):
        g = _FakeGate({"lake_paranoid": False}, paranoid_row=True)
        self.assertIsInstance(base.select(g, "auto"), standalone.StandaloneBackend)
        self.assertIsInstance(base.select(g, None), standalone.StandaloneBackend)

    def test_auto_picks_paranoid_when_capable_and_asked_for(self):
        g = _FakeGate({"lake_paranoid": True}, paranoid_row=True)
        self.assertIsInstance(base.select(g, None), lake_paranoid.LakeParanoidBackend)

    def test_auto_keeps_standalone_when_the_profile_has_no_paranoid_row(self):
        # a capable Lake never upgrades a profile that did not ask: the rows the profile declares are the rows it gets
        g = _FakeGate({"lake_paranoid": True})
        self.assertIsInstance(base.select(g, None), standalone.StandaloneBackend)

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

    def test_paranoid_row_validates_as_a_lake_checker(self):
        doc = copy.deepcopy(profile_mod.load(PROFILE).doc)
        doc.pop("digest")
        doc["checkers"].append(PARANOID_ROW)
        pinned = profile_mod.pin(doc)
        self.assertEqual(pinned["checkers"][-1]["kind"], "lake")


def _run(candidate, backend):
    with tempfile.TemporaryDirectory() as out:
        proc = subprocess.run(
            [sys.executable, "-m", "qed_leaf", "verify", "--profile", profile_id("standalone"), "--protected", str(PROTECTED),
             "--candidate", str(candidate), "--output", out, "--tools-dir", TOOLS, "--backend", backend],
            capture_output=True, text=True, timeout=1200, env={**os.environ, "PYTHONPATH": str(REPO)})
        return json.loads(proc.stdout.strip().splitlines()[-1])


def _tools_ready():
    return bool(shutil.which("lean") and TOOLS and exporter_ready(TOOLS))


@unittest.skipUnless(_tools_ready(), "needs pinned Lean + QEDLEAF_TOOLS_DIR")
class BackendEndToEndTests(unittest.TestCase):
    def test_standalone_passes_pilot(self):
        summary = _run(REPO / "examples/pilot-candidate", "standalone")
        self.assertEqual(summary["status"], "passed")

    def test_forced_paranoid_without_capability_is_inconclusive(self):
        # Lean 4.33.1 has no `lake comparator --paranoid`; forcing the backend there must be inconclusive, never a
        # silent downgrade to standalone or a pass. On a Lake that has the flag the forced run judges the pilot.
        summary = _run(REPO / "examples/pilot-candidate", "lake-paranoid")
        lake_has_flag = bundled("con-ron")   # 4.35+ bundles the checkers `--paranoid` runs
        self.assertEqual(summary["status"], "passed" if lake_has_flag else "inconclusive", summary.get("reasons"))


if __name__ == "__main__":
    unittest.main()
