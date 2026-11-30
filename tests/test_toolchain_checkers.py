"""Checkers bundled with the toolchain (Lean 4.35 ships con-leche, con-ron, nanoda_bin, lean4lean,
leanchecker-paranoid and leanexport), the exit tables of the new checkers, and the `lake-paranoid` row."""
from __future__ import annotations

import copy
import tempfile
import unittest
from pathlib import Path

from profiles_under_test import profile_path
from qed_leaf.gate import manifest, outcome, profile as profile_mod
from qed_leaf.gate.backends import lake_paranoid
from qed_leaf.gate.hashing import digest_file

PROFILE = profile_path("standalone")
ARENA_TABLE = {"0": "accepted", "1": "rejected", "2": "unsupported", "3": "crash"}
CON_RON = {"name": "con-ron", "required": True, "kind": "toolchain", "role": "kernel", "args": ["--verified", "--jobs=2", "{export}"],
           "exit_codes": ARENA_TABLE}
NANODA = {"name": "nanoda", "required": False, "kind": "toolchain", "role": "kernel", "executable": "nanoda_bin",
          "args": ["{config}"], "exit_codes": {"0": "accepted", "1": "rejected"}}
LEANEXPORT = {"executable": "leanexport", "kind": "toolchain", "version": "3.1.0", "format_version": "3.1.0"}
PARANOID_ROW = {"name": "lake-paranoid", "required": True, "kind": "lake", "args": ["--paranoid", "--inadvisably-no-sandbox"],
                "exit_codes": {"0": "accepted", "1": "rejected", "2": "crash"}}


def base_doc() -> dict:
    doc = copy.deepcopy(profile_mod.load(PROFILE).doc)
    doc.pop("digest")
    return doc


class ToolchainCheckerProfileTests(unittest.TestCase):
    def test_toolchain_binaries_follow_the_profile(self):
        doc = base_doc()
        base = {"lean": "lean", "lake": "lake", "leanchecker": "leanchecker"}
        if doc["exporter"]["kind"] == "toolchain":          # the 4.35 family: the exporter is bundled too
            base[doc["exporter"]["executable"]] = doc["exporter"]["executable"]
        self.assertEqual(profile_mod.toolchain_binaries(doc), base)
        doc["exporter"] = dict(LEANEXPORT)
        doc["checkers"] += [copy.deepcopy(NANODA), copy.deepcopy(CON_RON)]
        bins = profile_mod.toolchain_binaries(doc)
        self.assertEqual(bins["nanoda"], "nanoda_bin")          # keyed by checker name, valued by executable
        self.assertEqual(bins["con-ron"], "con-ron")
        self.assertEqual(bins["leanexport"], "leanexport")      # the exporter is keyed by its executable
        self.assertNotIn("lean-build", bins)                    # a step run through lake, not a binary

    def test_toolchain_kernels_validate_only_with_pinned_digests(self):
        doc = base_doc()
        doc["checkers"].append(copy.deepcopy(CON_RON))
        with self.assertRaises(profile_mod.ProfileError):
            profile_mod.pin(doc)                                # no digest for the bundled binary
        doc["binaries"]["con-ron"] = {"sha256": "a" * 64}
        self.assertEqual(profile_mod.pin(doc)["checkers"][-1]["kind"], "toolchain")
        bad = base_doc()
        bad["checkers"].append({"name": "k", "required": False, "kind": "internal", "role": "kernel", "exit_codes": {"0": "accepted"}})
        with self.assertRaises(profile_mod.ProfileError):
            profile_mod.pin(bad)                                # an internal kernel is still refused
        exp = base_doc()
        exp["exporter"] = dict(LEANEXPORT)
        exp["binaries"].pop("leanexport", None)                 # (already pinned in the 4.35 family)
        with self.assertRaises(profile_mod.ProfileError):
            profile_mod.pin(exp)                                # a bundled exporter needs its digest too
        exp["binaries"]["leanexport"] = {"sha256": "b" * 64}
        profile_mod.pin(exp)
        named = base_doc()
        named["checkers"].append({**copy.deepcopy(NANODA), "executable": ""})
        named["binaries"]["nanoda"] = {"sha256": "c" * 64}
        with self.assertRaises(profile_mod.ProfileError):
            profile_mod.pin(named)                              # an executable must be a name

    def test_paranoid_row_is_a_lake_checker(self):
        doc = base_doc()
        doc["checkers"].append(copy.deepcopy(PARANOID_ROW))
        pinned = profile_mod.pin(doc)
        self.assertEqual(pinned["checkers"][-1]["kind"], "lake")
        self.assertNotIn("lake-paranoid", profile_mod.toolchain_binaries(pinned))


class ToolchainCheckerManifestTests(unittest.TestCase):
    @staticmethod
    def _fake_toolchain(tmp: str, names: tuple[str, ...]) -> Path:
        root = Path(tmp) / "toolchain"
        (root / "bin").mkdir(parents=True)
        for name in names:
            exe = root / "bin" / name
            exe.write_text(f"#!/bin/sh\necho '{name}'\n", encoding="utf-8")
            exe.chmod(0o755)
        return root

    def _pinned(self, root: Path, extra_checkers: list[dict], digests: dict[str, str]) -> profile_mod.Profile:
        doc = base_doc()
        doc["checkers"] += copy.deepcopy(extra_checkers)
        for name in ("lean", "lake", "leanchecker"):
            doc["binaries"][name] = {"sha256": digest_file(root / "bin" / name)}
        for name, sha in digests.items():
            doc["binaries"][name] = {"sha256": sha}
        return profile_mod.Profile(profile_mod.pin(doc))

    def test_bundled_checker_resolves_in_the_toolchain_and_its_digest_is_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._fake_toolchain(tmp, ("lean", "lake", "leanchecker", "nanoda_bin"))
            env = {"PATH": "/usr/bin:/bin", "QEDLEAF_TOOLCHAIN_ROOT": str(root), "QEDLEAF_TOOLS_DIR": tmp}
            good = self._pinned(root, [NANODA], {"nanoda": digest_file(root / "bin" / "nanoda_bin")})
            man = manifest.build(good, env)
            entry = man.binaries["nanoda"]
            self.assertEqual((entry["kind"], entry["executable"]), ("toolchain", "nanoda_bin"))
            self.assertTrue(entry["path"].endswith("nanoda_bin"))
            self.assertFalse([p for p in man.problems if "nanoda" in p], man.problems)
            self.assertEqual(man.path("nanoda"), entry["path"])    # the pipeline looks a kernel up by its checker name

            wrong = self._pinned(root, [NANODA], {"nanoda": "0" * 64})
            self.assertTrue(any(p.startswith("hash-mismatch: nanoda") for p in manifest.build(wrong, env).problems))

            absent = self._pinned(root, [CON_RON], {"con-ron": "0" * 64})
            self.assertTrue(any(p.startswith("missing-binary: con-ron") for p in manifest.build(absent, env).problems))


class NewExitTablesTests(unittest.TestCase):
    def test_con_ron_and_ind_models_follow_the_arena_contract(self):
        for chk in ("con-ron", "ind-models"):
            self.assertEqual([outcome.map_exit(chk, code, None) for code in (0, 1, 2, 3, 4)],
                             ["accepted", "rejected", "unsupported", "crash", "crash"], chk)

    def test_lake_paranoid_setup_error_is_never_a_verdict(self):
        self.assertEqual([outcome.map_exit("lake-paranoid", code, None) for code in (0, 1, 2, 3)],
                         ["accepted", "rejected", "crash", "crash"])
        self.assertEqual(outcome.map_exit("leanchecker-paranoid", 1, None), "rejected")


class _RecorderGate:
    def __init__(self, caps: dict, doc: dict, override: str | None = None):
        self.manifest = type("M", (), {"capabilities": caps})()
        self.profile = profile_mod.Profile(doc)
        self.evidence = type("E", (), {"toolchain_matches": True})()
        self.backend_override = override
        self.rows: list[tuple] = []
        self.reasons: list[str] = []

    def _inconclusive(self, why: str) -> None:
        self.reasons.append(why)

    def _all_targets(self, checker, state, rec, binary="", diagnostic="", input_digest="", facts=None) -> None:
        self.rows.append((checker, state))


class ParanoidRowTests(unittest.TestCase):
    def test_row_is_not_run_without_the_flag_and_the_run_is_inconclusive(self):
        doc = base_doc()
        doc["checkers"].append(copy.deepcopy(PARANOID_ROW))
        gate = _RecorderGate({"lake_paranoid": False, "probed_with": "Lake version 5.0.0-src+819816b"}, profile_mod.pin(doc))
        lake_paranoid.LakeParanoidBackend().run_paranoid(gate)
        self.assertEqual(gate.rows, [("lake-paranoid", "not-run")])
        self.assertTrue(gate.reasons and "paranoid" in gate.reasons[0], gate.reasons)
        self.assertTrue(gate.evidence.toolchain_matches)          # declared by the profile: the row's not-run decides
        # forced with --backend lake-paranoid: a demanded capability the toolchain lacks is a toolchain fact the
        # Lean policy reads (reasons alone never reach it)
        forced = _RecorderGate({"lake_paranoid": False, "probed_with": "Lake version 5.0.0-src+819816b"}, profile_mod.pin(doc),
                               override="lake-paranoid")
        lake_paranoid.LakeParanoidBackend().run_paranoid(forced)
        self.assertFalse(forced.evidence.toolchain_matches)


class KernelDisagreementTests(unittest.TestCase):
    """An advisory kernel row's rejection of a kernel-accepted candidate blocks `passed` (measured gap: under the
    4.35 kernels profile a run passed while lean4lean said rejected, because only ledger disagreements set the flag)."""

    def _run(self):
        from qed_leaf.gate.pipeline import GateRun
        from test_gate_m1 import good_evidence
        self._tmp = tempfile.TemporaryDirectory()
        prof = profile_mod.load(PROFILE)
        run = GateRun(PROFILE, PROFILE.parent.parent, PROFILE.parent, Path(self._tmp.name))
        run.profile = prof
        run.evidence = good_evidence(prof)
        return run, prof

    def tearDown(self):
        if hasattr(self, "_tmp"):
            self._tmp.cleanup()

    def test_rejection_of_a_kernel_accepted_candidate_is_a_disagreement(self):
        from qed_leaf.gate import decide
        run, prof = self._run()
        self.assertEqual(decide.explain(prof.doc, run.evidence.to_json())["outcome"], "passed")
        run._note_kernel_disagreement("lean4lean", "rejected", "uncaught exception: failed to read file")
        self.assertTrue(run.evidence.disagreement)
        self.assertEqual({d["checker"] for d in run.evidence.disagreements}, {"lean4lean"})
        self.assertEqual({d["target"] for d in run.evidence.disagreements}, set(prof.target_names))
        verdict = decide.explain(prof.doc, run.evidence.to_json())
        self.assertEqual(verdict["outcome"], "inconclusive")
        self.assertTrue(any("lean4lean disagreed" in r for r in verdict["reasons"]), verdict["reasons"])

    def test_crash_unsupported_or_agreement_is_not_a_disagreement(self):
        run, prof = self._run()
        run._note_kernel_disagreement("nanoda", "crash", "panic")
        run._note_kernel_disagreement("con-ron", "unsupported", "declined: non-standard axiom")
        self.assertFalse(run.evidence.disagreement)
        for t in prof.target_names:                       # the Lean kernel rejected too: agreement, not disagreement
            run.evidence.set_cell("leanchecker", t, "rejected")
        run._note_kernel_disagreement("con-ron", "rejected", "type mismatch")
        self.assertFalse(run.evidence.disagreement)
        self.assertEqual(run.evidence.disagreements, [])


class LedgerWithoutAdapterTests(unittest.TestCase):
    """`implemented_by` and `extern` are attributes only the Lean adapter sees. When the adapter did not run and
    no initializer explains why, the execution ledger is unknown and the ledger audit must not accept."""

    def _run(self, marked=()):
        from qed_leaf.gate.export_stream import ExportIndex
        from qed_leaf.gate.pipeline import GateRun
        from test_gate_m1 import good_evidence
        self._tmp = tempfile.TemporaryDirectory()
        prof = profile_mod.load(PROFILE)
        run = GateRun(PROFILE, PROFILE.parent.parent, PROFILE.parent, Path(self._tmp.name))
        run.profile = prof
        run.evidence = good_evidence(prof)
        fixtures = PROFILE.parent.parent.parent / "tests" / "fixtures"
        exp = ExportIndex.scan(fixtures / "pilot.export.ndjson", "3.1.0", marked=marked)
        return run, prof, exp

    def _facts(self, exp, prof, extra=()):
        """Adapter rows for the targets (axioms agreeing with the export) plus ``extra`` rows."""
        return [{"name": t, "module": "Solution", "axioms": exp.logical_ledger(t)} for t in prof.target_names] + list(extra)

    def test_an_adapter_failure_after_a_clean_initializer_scan_leaves_the_audit_not_run(self):
        # the gap closed on 2026-11-28: the scan ran and found no initializer, then the adapter failed. Without its
        # facts `implemented_by`/`extern` are invisible, so the audit must not accept on the export alone.
        run, prof, exp = self._run()
        run._candidate_facts = None
        run._initializers = []
        run._audit_ledgers(exp, ["Solution"])
        self.assertEqual({run.evidence.cell("ledger-audit", t) for t in prof.target_names}, {"not-run"})

    def test_a_marked_declaration_counts_for_exactly_the_targets_that_reach_it(self):
        # the adapter reports `implemented_by` on a declaration; the export index follows it through the export:
        # the target whose proof reaches it is rejected, the witness that does not stays accepted
        from qed_leaf.gate.export_stream import ExportIndex
        fixture = PROFILE.parent.parent.parent / "tests" / "fixtures" / "pilot.export.ndjson"
        prof = profile_mod.load(PROFILE)
        first, witness = prof.target_names[0], prof.target_names[1]
        # a declaration the first target's proof reaches and the witness does not: mark every declaration once
        everything = ExportIndex.scan(fixture, "3.1.0", marked=set(ExportIndex.scan(fixture, "3.1.0").decls))
        candidates = sorted(set(everything.lean_marked(first)) - set(everything.lean_marked(witness)) - {first})
        self.assertTrue(candidates, "the pilot's first target must reach a declaration its witness does not")
        evil = candidates[0]
        run, prof, exp = self._run(marked={evil})
        run._candidate_facts = self._facts(exp, prof, [{"name": evil, "module": "Solution", "mark_only": True,
                                                        "implemented_by": "evil.impl", "extern": False}])
        run._initializers = []
        run._audit_ledgers(exp, ["Solution"])
        self.assertEqual(run.evidence.cell("ledger-audit", first), "rejected")
        self.assertIn(f"implemented_by:{evil}->evil.impl", run.evidence.ledgers[first]["execution"])
        self.assertEqual(run.evidence.cell("ledger-audit", witness), "accepted")
        self.assertEqual(run.evidence.ledgers[witness]["execution"], [])

    def tearDown(self):
        if hasattr(self, "_tmp"):
            self._tmp.cleanup()

    def test_no_adapter_facts_and_no_initializers_leaves_the_audit_not_run(self):
        run, prof, exp = self._run()
        run._candidate_facts = None
        run._initializers = None
        run._audit_ledgers(exp, ["Solution"])
        self.assertEqual({run.evidence.cell("ledger-audit", t) for t in prof.target_names}, {"not-run"})

    def test_declared_initializers_are_audited_without_the_adapter(self):
        run, prof, exp = self._run()
        run._candidate_facts = None
        run._initializers = [{"name": "Solution.token", "module": "Solution"}]
        run._audit_ledgers(exp, ["Solution"])
        self.assertEqual({run.evidence.cell("ledger-audit", t) for t in prof.target_names}, {"rejected"})
        self.assertTrue(all("initializer:Solution.token" in run.evidence.ledgers[t]["execution"] for t in prof.target_names))


if __name__ == "__main__":
    unittest.main()
