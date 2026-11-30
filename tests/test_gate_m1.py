"""M1 exit tests.

Every failure mode named in the milestone — missing binary, wrong hash,
malformed export, timeout, unsupported checker feature, checker rejection —
must be unable to produce `passed`, at the outcome-mapping level, at the
manifest level and at the (pre-check) decision level.
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from qed_leaf.gate import decide, manifest, outcome, profile
from qed_leaf.gate.contract import STATES, BackendResult
from qed_leaf.gate.evidence import Evidence

from profiles_under_test import exporter_ready, profile_path

REPO = Path(__file__).resolve().parent.parent
PROFILE_PATH = profile_path("standalone")
INDEX_PATH = REPO / "protected/index.json"


def load_profile() -> profile.Profile:
    return profile.load(PROFILE_PATH)


def good_evidence(prof: profile.Profile) -> Evidence:
    """Evidence for a run in which everything the profile requires succeeded."""
    ev = Evidence(profile_id=prof.id, profile_digest=prof.digest, toolchain_matches=True, sandbox_ok=True,
                  protected_digest_matches=True, candidate_pins_match=True, export_well_formed=True,
                  export_format_version="3.1.0")
    ev.targets_present = list(prof.target_names)
    for t in prof.target_names:
        for c in prof.required_checkers:
            ev.set_cell(c, t, "accepted")
        ev.ledgers[t] = {"logical": [], "execution": []}
    for t in prof.targets:
        for o in t.get("obligations", []):
            ev.obligations.append({"target": t["name"], "obligation": o, "satisfied": True, "detail": "witness accepted"})
    return ev


class OutcomeMappingTests(unittest.TestCase):
    def test_unknown_exit_codes_never_accept(self):
        for checker in outcome.DEFAULT_EXIT_TABLES:
            for code in (2, 3, 4, 42, 127, 255):
                state = outcome.map_exit(checker, code, None)
                self.assertNotEqual(state, "accepted", f"{checker} exit {code}")
                self.assertIn(state, STATES)

    def test_timeouts_oom_and_missing_binaries_are_inconclusive_states(self):
        self.assertEqual(outcome.map_exit("leanchecker", 0, "timeout"), "timeout")
        self.assertEqual(outcome.map_exit("leanchecker", 0, "oom"), "oom")
        self.assertEqual(outcome.map_exit("leanchecker", None, "missing-binary"), "not-run")
        self.assertEqual(outcome.map_exit("leanchecker", None, None), "crash")
        self.assertEqual(outcome.map_exit("leanchecker", -9, None), "oom")
        self.assertEqual(outcome.map_exit("leanchecker", 0, "sandbox-unavailable"), "crash")

    def test_con_leche_unsupported_feature_is_not_a_rejection(self):
        self.assertEqual(outcome.map_exit("con-leche", 2, None), "unsupported")
        self.assertEqual(outcome.map_exit("con-leche", 3, None), "crash")
        self.assertEqual(outcome.map_exit("con-leche", 1, None), "rejected")
        self.assertEqual(outcome.map_exit("con-leche", 0, None), "accepted")

    def test_pinned_table_overrides_defaults_but_cannot_invent_states(self):
        self.assertEqual(outcome.map_exit("x", 7, None, {"0": "accepted", "7": "rejected"}), "rejected")
        with self.assertRaises(ValueError):
            outcome.map_exit("x", 0, None, {"0": "passed"})


class ProfileTests(unittest.TestCase):
    def test_committed_profile_is_pinned_and_indexed(self):
        prof = load_profile()
        self.assertEqual(prof.digest, profile.compute_digest(prof.doc))
        profile.verify_against_index(prof, INDEX_PATH)

    def test_tampered_profile_is_refused(self):
        doc = copy.deepcopy(load_profile().doc)
        doc["permitted_axioms"].append("Lean.trustCompiler")
        with self.assertRaises(profile.ProfileError):
            profile.validate(doc)
        doc = copy.deepcopy(load_profile().doc)
        doc["digest"] = "0" * 64
        with self.assertRaises(profile.ProfileError):
            profile.validate(doc)

    def test_sorry_and_unsound_shapes_are_rejected_at_pin_time(self):
        base = copy.deepcopy(load_profile().doc)
        for mutate, msg in [
            (lambda d: d["permitted_axioms"].append("sorryAx"), "sorryAx"),
            (lambda d: d["checkers"].__setitem__(0, {**d["checkers"][0], "exit_codes": {"0": "accepted", "1": "accepted"}}), "table"),
            (lambda d: d["checkers"].__setitem__(0, {**d["checkers"][0], "exit_codes": {"1": "rejected"}}), "exit 0"),
            (lambda d: d["sandbox"].__setitem__("required", False), "sandbox"),
            (lambda d: d["targets"].append({"name": "orphan", "kind": "theorem", "obligations": ["nonvacuous"]}), "witness"),
            (lambda d: d.__setitem__("assurance_level", "high"), "signing"),
            (lambda d: d["candidate"]["modules"].append("Challenge"), "disjoint"),
        ]:
            doc = copy.deepcopy(base)
            mutate(doc)
            with self.assertRaises(profile.ProfileError, msg=msg):
                profile.pin(doc)

    def test_index_mismatch_is_refused(self):
        prof = load_profile()
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / "index.json"
            index.write_text(json.dumps({"schema": "qedleaf-protected-index/1",
                                         "profiles": {prof.id: {"digest": "f" * 64}}}), encoding="utf-8")
            with self.assertRaises(profile.ProfileError):
                profile.verify_against_index(prof, index)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.prof = load_profile()

    def test_missing_toolchain_is_a_problem(self):
        man = manifest.build(self.prof, {"PATH": "/nonexistent", "QEDLEAF_TOOLCHAIN_ROOT": "/nonexistent"})
        self.assertFalse(man.ok)
        self.assertTrue(any(p.startswith("toolchain:") for p in man.problems), man.problems)

    def test_wrong_hash_is_a_problem(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "toolchain"
            (root / "bin").mkdir(parents=True)
            for name in ("lean", "lake", "leanchecker"):
                exe = root / "bin" / name
                exe.write_text("#!/bin/sh\necho 'Lean (version 4.33.1, x86_64-unknown-linux-gnu, commit 819816b2e0a3bf405af45ae5c7af2491d8f5bee6, Release)'\n",
                               encoding="utf-8")
                exe.chmod(0o755)
            man = manifest.build(self.prof, {"PATH": "/usr/bin:/bin", "QEDLEAF_TOOLCHAIN_ROOT": str(root),
                                             "QEDLEAF_TOOLS_DIR": tmp})
            self.assertFalse(man.ok)
            self.assertTrue(any(p.startswith("hash-mismatch: lean") for p in man.problems), man.problems)
            # the exporter is absent whichever kind it is: lean4export (standalone, 4.33.1) or the toolchain's
            # leanexport (4.35.0), which the fake toolchain does not carry either
            exporter = self.prof.doc["exporter"]["executable"]
            self.assertTrue(any(p.startswith(f"missing-binary: {exporter}") for p in man.problems), man.problems)

    @unittest.skipUnless(shutil.which("lean") and os.environ.get("QEDLEAF_TOOLS_DIR")
                         and exporter_ready(os.environ.get("QEDLEAF_TOOLS_DIR", "")),
                         "needs the pinned toolchain and QEDLEAF_TOOLS_DIR with the exporter (profiles pin the Linux binaries)")
    def test_real_environment_verifies(self):
        man = manifest.build(self.prof)
        self.assertTrue(man.ok, man.problems)
        # Lean 4.33.1's Lake has no `comparator --paranoid`, 4.35.0's has; the profile records what was probed
        self.assertEqual(man.capabilities["lake_paranoid"], self.prof.doc["capabilities"]["lake_paranoid"])


class DecisionTests(unittest.TestCase):
    def setUp(self):
        self.prof = load_profile()

    def test_complete_evidence_passes_precheck(self):
        ev = good_evidence(self.prof)
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "passed")

    def test_every_non_accepted_state_blocks_passed(self):
        for state in STATES:
            if state == "accepted":
                continue
            for checker in self.prof.required_checkers:
                ev = good_evidence(self.prof)
                ev.set_cell(checker, "pilot_add_zero", state)
                got = decide.precheck(self.prof, ev.to_json())
                self.assertNotEqual(got, "passed", f"{checker}={state}")
                if state == "rejected":
                    self.assertEqual(got, "failed", f"{checker}={state}")
                else:
                    self.assertEqual(got, "inconclusive", f"{checker}={state}")

    def test_environment_flags_force_inconclusive_even_with_rejections(self):
        for flag in decide.ENVIRONMENT_FLAGS:
            ev = good_evidence(self.prof)
            setattr(ev, flag, False)
            ev.set_cell("leanchecker", "pilot_add_zero", "rejected")
            self.assertEqual(decide.precheck(self.prof, ev.to_json()), "inconclusive", flag)

    def test_malformed_export_is_inconclusive(self):
        ev = good_evidence(self.prof)
        ev.export_well_formed = False
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "inconclusive")

    def test_missing_target_fails_when_build_accepted(self):
        ev = good_evidence(self.prof)
        ev.targets_present = ["pilot_add_zero_witness"]
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "failed")

    def test_ledger_violations_fail(self):
        ev = good_evidence(self.prof)
        ev.ledgers["pilot_add_zero"] = {"logical": ["sorryAx"], "execution": []}
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "failed")
        ev = good_evidence(self.prof)
        ev.ledgers["pilot_add_zero"] = {"logical": [], "execution": ["implemented_by:Foo.bar"]}
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "failed")
        ev = good_evidence(self.prof)
        ev.ledgers["pilot_add_zero"] = {"logical": ["Lean.trustCompiler"], "execution": []}
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "failed")

    def test_unsatisfied_or_unevaluated_obligation_blocks(self):
        ev = good_evidence(self.prof)
        ev.obligations[0]["satisfied"] = False
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "failed")
        ev = good_evidence(self.prof)
        ev.obligations = []
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "inconclusive")

    def test_disagreement_is_inconclusive_not_failed(self):
        ev = good_evidence(self.prof)
        ev.disagreement = True
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "inconclusive")

    def test_evidence_for_another_profile_is_inconclusive(self):
        ev = good_evidence(self.prof)
        ev.profile_digest = "0" * 64
        self.assertEqual(decide.precheck(self.prof, ev.to_json()), "inconclusive")

    def test_backend_result_state_is_closed(self):
        with self.assertRaises(ValueError):
            BackendResult(checker="x", target="t", state="passed")


class SeparationTests(unittest.TestCase):
    """Invariant 6: the gate never imports the advisor or any AI client."""

    def test_gate_import_graph(self):
        import ast
        forbidden = ("qed_leaf.advisor", "qed_leaf.ai", "openai", "anthropic", "requests", "urllib.request", "httpx")
        for path in (REPO / "qed_leaf/gate").rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    mod = node.module or ""
                    if node.level:  # relative import: resolve within qed_leaf
                        pkg = ".".join(path.relative_to(REPO).with_suffix("").parts[:-node.level] if node.level > 1 else path.relative_to(REPO).with_suffix("").parts[:-1])
                        mod = f"{pkg}.{mod}" if mod else pkg
                    names = [mod]
                for name in names:
                    for bad in forbidden:
                        self.assertFalse(name == bad or name.startswith(bad + "."), f"{path} imports {name}")
        for path in (REPO / "qed_leaf/sandbox").rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("qed_leaf.advisor", text)


if __name__ == "__main__":
    unittest.main()
