"""What the full Riemann Hypothesis run (cluster job 14608, 2026-11-28) taught the Gate.

1. Lean 4.37 generates, for every inductive type with several constructors, `T.ctorIdx` (a definition by `casesOn`
   the kernel checks) with `@[implemented_by T.ctorIdx._impl]` (an unsafe function reading the runtime tag). The
   ledger audit refused all five targets over 27 of them. The adapter now verifies the pair's shape, and a verified
   pair is reported, not policed; a look-alike with any other body is still refused.
2. `leanchecker --fresh` rebuilds the whole closure (1,379,174 declarations) in one process and reached the 1.1 TB
   cap after 8 h. `mode: per-module` replays each module against its imports, in many processes; the row is only
   accepted when every module of the closure was replayed, and any kernel rejection is a rejection.
3. A `solo` kernel row runs after every other checker, alone; an advisory row is the kernel's first choice when
   memory runs out.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

from qed_leaf.gate import profile as profile_mod
from qed_leaf.gate.backends.standalone import StandaloneBackend
from qed_leaf.gate.evidence import Evidence
from qed_leaf.gate.export_stream import ExportIndex
from qed_leaf.gate.pipeline import GateRun, replay_verdict
from qed_leaf.gate.runner import ProcessRecord

from profiles_under_test import profile_path

PROFILE = profile_path("standalone")
FIXTURES = Path(__file__).resolve().parent / "fixtures"
REPO = Path(__file__).resolve().parent.parent


class GeneratedCtorIdxTests(unittest.TestCase):
    """tests/fixtures/ctoridx.lean, exported by Lean 4.37.0-rc1's leanexport: `QShade.uses` reaches the generated
    `QShade.ctorIdx`, `QFake.uses` the hand-written `QFake.ctorIdx` (its `_impl` returns 42)."""

    def _audit(self, shade_generated: bool, fake_generated: bool):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = GateRun(PROFILE, PROFILE.parent.parent, PROFILE.parent, Path(tmp.name))
        run.profile = profile_mod.load(PROFILE)
        run.profile.doc["targets"] = [{"name": "QShade.uses", "kind": "theorem"}, {"name": "QFake.uses", "kind": "theorem"}]
        run.evidence = Evidence(profile_id=run.profile.id, profile_digest=run.profile.digest)
        marked = {"QShade.ctorIdx", "QFake.ctorIdx"}
        exp = ExportIndex.scan(FIXTURES / "ctoridx.export.ndjson", "3.1.0", marked=marked)
        self.assertTrue(exp.well_formed)
        run._candidate_facts = [{"name": t, "module": "QCtor", "axioms": exp.logical_ledger(t)} for t in run.profile.target_names] + [
            {"name": "QShade.ctorIdx", "module": "QCtor", "mark_only": True, "implemented_by": "QShade.ctorIdx._impl",
             "extern": False, "generated": shade_generated},
            {"name": "QFake.ctorIdx", "module": "QCtor", "mark_only": True, "implemented_by": "QFake.ctorIdx._impl",
             "extern": False, "generated": fake_generated}]
        run._initializers = []
        run._audit_ledgers(exp, ["QCtor"])
        return run

    def test_a_verified_generated_pair_is_reported_not_policed(self):
        # the adapter's verdict as measured on 4.37.0-rc1: the generated `_impl` names [QShade, getObjTagNat], the
        # look-alike [QFake, OfNat.ofNat, Nat, instOfNatNat]
        run = self._audit(shade_generated=True, fake_generated=False)
        self.assertEqual(run.evidence.cell("ledger-audit", "QShade.uses"), "accepted")
        self.assertEqual(run.evidence.ledgers["QShade.uses"]["execution"], [])
        audit = [r for r in run.evidence.results if r["checker"] == "ledger-audit" and r["target"] == "QShade.uses"][0]
        self.assertEqual(audit["facts"]["generated_execution_boundaries"],
                         ["implemented_by:QShade.ctorIdx->QShade.ctorIdx._impl"])
        self.assertEqual(run.evidence.cell("ledger-audit", "QFake.uses"), "rejected")
        self.assertEqual(run.evidence.ledgers["QFake.uses"]["execution"], ["implemented_by:QFake.ctorIdx->QFake.ctorIdx._impl"])

    def test_the_name_alone_exempts_nothing(self):
        # without the adapter's verification the pair is an ordinary `implemented_by`
        run = self._audit(shade_generated=False, fake_generated=False)
        self.assertEqual(run.evidence.cell("ledger-audit", "QShade.uses"), "rejected")

    def test_a_generated_flag_on_another_shape_exempts_nothing(self):
        from qed_leaf.gate.pipeline import _is_generated_mark
        row = {"name": "Evil.ctorIdx", "implemented_by": "Evil.payload", "generated": True}
        self.assertFalse(_is_generated_mark(row, "implemented_by:Evil.ctorIdx->Evil.payload"))
        row = {"name": "Evil.run", "implemented_by": "Evil.run._impl", "generated": True}
        self.assertFalse(_is_generated_mark(row, "implemented_by:Evil.run->Evil.run._impl"))
        row = {"name": "T.ctorIdx", "implemented_by": "T.ctorIdx._impl", "generated": True, "extern": True}
        self.assertFalse(_is_generated_mark(row, "extern:T.ctorIdx"))


class PartialDefTests(unittest.TestCase):
    """Red team r20 passed the local 4.37 Gate on 2026-11-29: a `partial def` is an opaque constant linked to its
    code by name only, the adapter reported it (`partial: true`), but the declarations the export index follows were
    only those with `implemented_by` or `extern`."""

    def test_partial_defs_are_among_the_followed_declarations(self):
        from qed_leaf.gate.pipeline import _marked_names
        facts = [{"name": "spin", "module": "Solution", "kind": "opaque", "partial": True, "unsafe_rec": "spin._unsafe_rec"},
                 {"name": "Lean.loop", "module": "Lean.Util", "mark_only": True, "partial": True},   # core: reported only
                 {"name": "plain", "module": "Solution", "partial": False},
                 {"name": "viaCompiled", "module": "Solution", "implemented_by": "cheatImpl"}]
        self.assertEqual(_marked_names(facts), ["spin", "viaCompiled"])

    def test_a_reached_partial_def_rejects_exactly_the_targets_that_reach_it(self):
        from qed_leaf.gate.pipeline import _marked_names
        fixture = FIXTURES / "pilot.export.ndjson"
        prof = profile_mod.load(PROFILE)
        first, witness = prof.target_names[0], prof.target_names[1]
        everything = ExportIndex.scan(fixture, "3.1.0", marked=set(ExportIndex.scan(fixture, "3.1.0").decls))
        spin = sorted(set(everything.lean_marked(first)) - set(everything.lean_marked(witness)) - {first})[0]
        facts = [{"name": t, "module": "Solution", "axioms": []} for t in prof.target_names]
        facts[0]["axioms"] = ExportIndex.scan(fixture, "3.1.0").logical_ledger(first)
        facts[1]["axioms"] = ExportIndex.scan(fixture, "3.1.0").logical_ledger(witness)
        facts.append({"name": spin, "module": "Solution", "kind": "opaque", "partial": True, "unsafe_rec": f"{spin}._unsafe_rec"})
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = GateRun(PROFILE, PROFILE.parent.parent, PROFILE.parent, Path(tmp.name))
        run.profile = prof
        run.evidence = Evidence(profile_id=prof.id, profile_digest=prof.digest)
        run._candidate_facts, run._initializers = facts, []
        run._audit_ledgers(ExportIndex.scan(fixture, "3.1.0", marked=set(_marked_names(facts))), ["Solution"])
        self.assertEqual(run.evidence.cell("ledger-audit", first), "rejected")
        self.assertIn(f"partial:{spin}", run.evidence.ledgers[first]["execution"])
        self.assertEqual(run.evidence.cell("ledger-audit", witness), "accepted")


def _report(checked, constants, rejected=(), errors=()):
    return {"checked": checked, "constants": constants, "rejected": list(rejected), "errors": list(errors)}


def _rec(code=0, reason=None):
    return ProcessRecord(["lean"], code, reason, "", "", 1.0)


class ReplayVerdictTests(unittest.TestCase):
    def test_every_module_replayed_is_accepted(self):
        state, diag, facts = replay_verdict(5, [(_rec(), _report(3, 30)), (_rec(), _report(2, 12))])
        self.assertEqual(state, "accepted")
        self.assertEqual((facts["checked"], facts["declarations"]), (5, 42))

    def test_a_kernel_rejection_is_a_rejection_whatever_else_failed(self):
        bad = {"module": "QUser", "error": "(kernel) declaration type mismatch"}
        state, diag, _ = replay_verdict(5, [(_rec(), _report(2, 3, rejected=[bad])), (_rec(-9), None)])
        self.assertEqual(state, "rejected")
        self.assertIn("QUser", diag)

    def test_a_process_out_of_memory_leaves_the_row_incomplete(self):
        state, _, facts = replay_verdict(5, [(_rec(), _report(3, 30)), (_rec(None, "oom"), None)])
        self.assertEqual(state, "oom")
        self.assertEqual(facts["failed_processes"], [1])

    def test_exit_zero_without_a_report_is_a_crash_not_an_acceptance(self):
        self.assertEqual(replay_verdict(1, [(_rec(0), None)])[0], "crash")

    def test_a_module_that_did_not_load_is_a_crash(self):
        state, diag, _ = replay_verdict(2, [(_rec(), _report(1, 4, errors=[{"module": "Gone", "error": "no olean"}]))])
        self.assertEqual(state, "crash")
        self.assertIn("Gone", diag)

    def test_fewer_modules_than_the_closure_is_never_accepted(self):
        state, diag, _ = replay_verdict(6, [(_rec(), _report(5, 50))])
        self.assertEqual(state, "crash")
        self.assertIn("5 of the 6", diag)

    # ---- the kernel gave up rather than judged (job 16762: shards at 300 GB against a 384 GiB `-M`) ----
    OOM = "(kernel) excessive memory consumption detected"

    def test_the_kernels_memory_exception_is_oom_not_a_rejection(self):
        report = dict(_report(4, 40), resources=[{"module": "Development.Heavy", "error": self.OOM}])
        state, diag, facts = replay_verdict(5, [(_rec(), report)])
        self.assertEqual(state, "oom")
        self.assertIn("Development.Heavy", diag)
        self.assertEqual(facts["rejected"], [])
        self.assertEqual(len(facts["resources"]), 1)

    def test_a_driver_that_still_files_it_under_rejected_is_corrected(self):
        report = _report(4, 40, rejected=[{"module": "Development.Heavy", "error": self.OOM}])
        state, _, facts = replay_verdict(5, [(_rec(), report)])
        self.assertEqual(state, "oom")
        self.assertEqual(facts["rejected"], [])

    def test_heartbeats_recursion_and_interruption_are_timeout_and_crash(self):
        for message, expected in (("(kernel) deterministic timeout", "timeout"),
                                  ("(kernel) deep recursion detected, use `set_option maxRecDepth <num>`", "crash"),
                                  ("(kernel) interrupted", "crash")):
            report = dict(_report(4, 40), resources=[{"module": "M", "error": message}])
            self.assertEqual(replay_verdict(5, [(_rec(), report)])[0], expected, message)

    def test_a_real_rejection_elsewhere_still_wins(self):
        report = dict(_report(3, 30), resources=[{"module": "Heavy", "error": self.OOM}],
                      rejected=[{"module": "QUser", "error": "(kernel) declaration type mismatch, 'bad'"}])
        self.assertEqual(replay_verdict(5, [(_rec(), report)])[0], "rejected")

    def test_a_sigkilled_shard_is_oom_the_node_ran_short(self):
        shards = [(_rec(), _report(3, 30)), (_rec(-9), None)]
        self.assertEqual(replay_verdict(5, shards)[0], "oom")


class ProfileKeyTests(unittest.TestCase):
    def _validate(self, checker: str, patch: dict) -> None:
        """Validate the standalone test profile with ``patch`` applied to ``checker``, re-sealed (so that only the
        rules under test can refuse it)."""
        doc = json.loads(PROFILE.read_text(encoding="utf-8"))
        next(c for c in doc["checkers"] if c["name"] == checker).update(patch)
        doc["digest"] = profile_mod.compute_digest(doc)
        profile_mod.validate(doc)

    def test_the_unpatched_profile_is_valid(self):
        self._validate("leanchecker", {})

    def test_per_module_replay_with_jobs_is_valid(self):
        self._validate("leanchecker", {"mode": "per-module", "jobs": 128})
        self._validate("leanchecker", {"mode": "fresh"})

    def test_mode_and_jobs_belong_to_leanchecker_only(self):
        for key, value in (("mode", "per-module"), ("jobs", 4)):
            with self.subTest(key=key), self.assertRaisesRegex(profile_mod.ProfileError, key):
                self._validate("lean-build", {key: value})

    def test_unknown_mode_and_bad_jobs_are_refused(self):
        for patch in ({"mode": "sometimes"}, {"jobs": 0}, {"jobs": True}, {"jobs": "8"}, {"jobs": 5000}):
            with self.subTest(patch=patch), self.assertRaisesRegex(profile_mod.ProfileError, next(iter(patch))):
                self._validate("leanchecker", patch)

    def test_solo_is_a_boolean_for_kernel_rows(self):
        with self.assertRaisesRegex(profile_mod.ProfileError, "solo"):
            self._validate("leanchecker", {"solo": True})

    def test_the_replays_own_memory_limit_and_fallback_view_are_per_module_settings(self):
        self._validate("leanchecker", {"mode": "per-module", "jobs": 128, "memory_mb": 131072, "fallback_level": "exported"})
        for patch in ({"memory_mb": 131072}, {"fallback_level": "exported"},                    # not in per-module mode
                      {"mode": "per-module", "memory_mb": 512}, {"mode": "per-module", "memory_mb": True},
                      {"mode": "per-module", "memory_mb": "lots"}, {"mode": "per-module", "fallback_level": "private"},
                      {"mode": "per-module", "fallback_level": "server"}):
            with self.subTest(patch=patch), self.assertRaisesRegex(profile_mod.ProfileError, "memory_mb|fallback_level"):
                self._validate("leanchecker", patch)
        with self.assertRaisesRegex(profile_mod.ProfileError, "fallback_level"):
            self._validate("lean-build", {"fallback_level": "exported"})


class SoloKernelTests(unittest.TestCase):
    def test_a_solo_row_runs_after_every_other_checker_alone(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = GateRun(PROFILE, PROFILE.parent.parent, PROFILE.parent, Path(tmp.name), env={"QEDLEAF_CHECKER_JOBS": "4"})
        run.profile = profile_mod.load(PROFILE)
        run.evidence = Evidence(profile_id=run.profile.id, profile_digest=run.profile.digest)
        for name, solo in (("whole", True), ("quick", False), ("slow", False)):
            run.profile.doc["checkers"].append({"name": name, "required": False, "kind": "standalone", "role": "kernel",
                                                "solo": solo, "exit_codes": {"0": "accepted", "1": "rejected"}})
        run._run_statement_checks = lambda: None
        run._run_vacuity_probe = lambda: None
        log, lock, running = [], threading.Lock(), set()

        def step(name, seconds):
            with lock:
                running.add(name)
                log.append(("start", name, frozenset(running)))
            time.sleep(seconds)
            with lock:
                running.discard(name)
                log.append(("end", name))

        run._run_leanchecker = lambda modules: step("leanchecker", 0.3)
        run._run_external_kernel = lambda chk: (step(chk["name"], {"slow": 0.4}.get(chk["name"], 0.05)), (chk["name"], "accepted", ""))[1]
        StandaloneBackend().run_checkers(run)
        starts = [e for e in log if e[0] == "start"]
        whole = next(e for e in starts if e[1] == "whole")
        self.assertEqual(whole[2], frozenset({"whole"}))            # alone
        self.assertEqual(log[-1], ("end", "whole"))                 # last
        self.assertEqual(run.evidence.invocation["solo_checkers"], ["whole"])

    def test_advisory_kernels_start_only_after_the_required_rows_have_finished(self):
        """Job 16762: lean4lean, nanoda and con-ron ran beside the replay's memory peak and were the OOM killer's
        first choice; none got to judge. Required rows first, advisory rows after them."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = GateRun(PROFILE, PROFILE.parent.parent, PROFILE.parent, Path(tmp.name), env={"QEDLEAF_CHECKER_JOBS": "8"})
        run.profile = profile_mod.load(PROFILE)
        run.evidence = Evidence(profile_id=run.profile.id, profile_digest=run.profile.digest)
        for name, required in (("must", True), ("maybe-a", False), ("maybe-b", False)):
            run.profile.doc["checkers"].append({"name": name, "required": required, "kind": "standalone", "role": "kernel",
                                                "exit_codes": {"0": "accepted", "1": "rejected"}})
        run._run_statement_checks = lambda: None
        run._run_vacuity_probe = lambda: None
        log, lock, running = [], threading.Lock(), set()

        def step(name, seconds):
            with lock:
                running.add(name)
                log.append(("start", name, frozenset(running)))
            time.sleep(seconds)
            with lock:
                running.discard(name)
                log.append(("end", name))

        run._run_leanchecker = lambda modules: step("leanchecker", 0.3)
        run._run_con_leche = lambda export, digest: step("con-leche", 0.1)
        run._run_external_kernel = lambda chk: (step(chk["name"], 0.05), (chk["name"], "accepted", ""))[1]
        StandaloneBackend().run_checkers(run)
        def at(kind, name):
            return next(i for i, e in enumerate(log) if e[0] == kind and e[1] == name)

        required_ended = max(at("end", n) for n in ("leanchecker", "must"))
        advisory_started = min(at("start", n) for n in ("maybe-a", "maybe-b"))
        self.assertLess(required_ended, advisory_started)
        # the required rows still run side by side: each starts before the other ends
        self.assertLess(at("start", "must"), at("end", "leanchecker"))
        self.assertLess(at("start", "leanchecker"), at("end", "must"))
        phases = run.evidence.invocation["checker_phases"]
        self.assertEqual(phases["required"][:1], ["leanchecker"])
        self.assertIn("must", phases["required"])
        self.assertEqual(sorted(phases["advisory"]), ["maybe-a", "maybe-b"])


def _lean437() -> Path | None:
    """The bin directory of Lean 4.37.0-rc1, if elan has it (the replay driver uses its module-data API)."""
    lean = shutil.which("lean")
    if not lean or os.environ.get("QEDLEAF_LIVE", "1") == "0":
        return None
    try:
        out = subprocess.run([lean, "+leanprover/lean4:v4.37.0-rc1", "--print-prefix"], capture_output=True, text=True,
                             timeout=120).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return Path(out, "bin") if out and Path(out, "bin").is_dir() else None


@unittest.skipUnless(_lean437(), "needs Lean 4.37.0-rc1 through elan (QEDLEAF_LIVE=0 skips)")
class ReplayDriverLiveTests(unittest.TestCase):
    """qed_leaf/Replay.lean against the toolchain: it lists a closure, replays modules, and rejects a proof whose
    import changed after it was compiled, as `leanchecker` does."""

    @classmethod
    def setUpClass(cls):
        cls.bin = _lean437()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.lean = str(cls.bin / ("lean.exe" if os.name == "nt" else "lean"))
        cls.env = dict(os.environ, LEAN_PATH=os.pathsep.join([str(cls.dir), str(cls.bin.parent / "lib" / "lean")]))
        (cls.dir / "QEDLeafAdapterReplay.lean").write_text((REPO / "qed_leaf" / "Replay.lean").read_text(encoding="utf-8"),
                                                          encoding="utf-8")
        cls._compile("QEDLeafAdapterReplay")
        (cls.dir / "Driver.lean").write_text("import Lean\nimport QEDLeafAdapterReplay\n\nqed_leaf_replay\n", encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    @classmethod
    def _compile(cls, module):
        subprocess.run([cls.lean, "-o", f"{module}.olean", f"{module}.lean"], cwd=cls.dir, env=cls.env, check=True,
                       capture_output=True, timeout=1200)

    def _drive(self, args):
        (self.dir / "args.json").write_text(json.dumps(args), encoding="utf-8")
        out = subprocess.run([self.lean, "Driver.lean"], cwd=self.dir, env=dict(self.env, QEDLEAF_REPLAY_ARGS="args.json"),
                             capture_output=True, text=True, timeout=1200).stdout
        lines = [ln.removeprefix("QED_LEAF_REPLAY=") for ln in out.splitlines() if ln.startswith("QED_LEAF_REPLAY=")]
        self.assertEqual(len(lines), 1, out[-2000:])
        return json.loads(lines[0])

    def test_each_module_is_reported_on_stderr_with_the_peak_rss(self):
        """A shard the node kills leaves no report; its progress file still names the module it was on (job 16788)."""
        (self.dir / "args.json").write_text(json.dumps({"modules": ["Init.Prelude", "Init.Coe"]}), encoding="utf-8")
        progress = self.dir / "progress.txt"
        proc = subprocess.run([self.lean, "Driver.lean"], cwd=self.dir, capture_output=True, text=True, timeout=1200,
                              env=dict(self.env, QEDLEAF_REPLAY_ARGS="args.json", QEDLEAF_REPLAY_PROGRESS=str(progress)))
        lines = [ln for ln in progress.read_text(encoding="utf-8").splitlines() if ln.startswith("QED_LEAF_REPLAY_PROGRESS ")]
        self.assertEqual([ln.split()[1:4] for ln in lines],
                         [["start", "1/2", "Init.Prelude"], ["done", "1/2", "Init.Prelude"],
                          ["start", "2/2", "Init.Coe"], ["done", "2/2", "Init.Coe"]], proc.stdout[-2000:] + proc.stderr[-2000:])
        done = lines[1].split()
        self.assertTrue(done[4].startswith("constants=") and int(done[4][len("constants="):]) > 0, done)
        self.assertTrue(done[5].startswith("peak_kb="), done)
        if os.name != "nt":
            self.assertGreater(int(done[5][len("peak_kb="):]), 0, "VmHWM is read from /proc on Linux")

    def _drive_at(self, level, args):
        """The driver with `QEDLEAF_REPLAY_LEVEL` set: the process and its report, or None when it gave none."""
        (self.dir / "args.json").write_text(json.dumps(args), encoding="utf-8")
        proc = subprocess.run([self.lean, "Driver.lean"], cwd=self.dir, capture_output=True, text=True, timeout=1200,
                              env=dict(self.env, QEDLEAF_REPLAY_ARGS="args.json", QEDLEAF_REPLAY_LEVEL=level))
        lines = [ln.removeprefix("QED_LEAF_REPLAY=") for ln in proc.stdout.splitlines() if ln.startswith("QED_LEAF_REPLAY=")]
        return proc, (json.loads(lines[0]) if len(lines) == 1 else None)

    def test_a_module_file_replays_against_the_view_its_compiler_had(self):
        """Lean checks a `module` file against the exported view of its imports (unexposed definitions opaque);
        leanchecker's private view lets the kernel unfold everything, and six RH modules then exceeded a terabyte
        (jobs 16788, 17841-17846). The driver replays at either level, says which, and counts the modules outside
        the module system, which have only the private view."""
        _, report = self._drive_at("exported", {"modules": ["Init.Coe", "Init.ByCases"]})
        self.assertEqual((report["checked"], report["rejected"], report["level"], report["not_module_system"]),
                         (2, [], "exported", 0), report)
        _, report = self._drive_at("private", {"modules": ["Init.Coe"]})
        self.assertEqual((report["checked"], report["level"], report["not_module_system"]), (1, "private", 0), report)
        (self.dir / "QPlain.lean").write_text("theorem QPlain.t : 1 + 1 = 2 := rfl\n", encoding="utf-8")
        self._compile("QPlain")                                     # no `module` keyword: compiled against everything
        _, report = self._drive_at("exported", {"modules": ["QPlain"]})
        self.assertEqual((report["checked"], report["level"], report["not_module_system"]), (1, "exported", 1), report)
        proc, report = self._drive_at("server", {"modules": ["Init.Coe"]})
        self.assertIsNone(report, "a level the driver does not offer is refused, not defaulted")
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("QEDLEAF_REPLAY_LEVEL", proc.stdout + proc.stderr)

    def test_closure_replay_and_a_stale_proof(self):
        closure = self._drive({"closure_of": ["Init.Data.List.Basic"]})["closure"]
        self.assertEqual(closure[0], "Init.Prelude")
        self.assertEqual(closure[-1], "Init.Data.List.Basic")
        report = self._drive({"modules": closure + ["No.Such.Module"]})
        self.assertEqual((report["checked"], report["rejected"]), (len(closure), []))
        self.assertEqual([e["module"] for e in report["errors"]], ["No.Such.Module"])
        (self.dir / "QDep.lean").write_text("def QDep.c : Nat := 1\n", encoding="utf-8")
        (self.dir / "QUser.lean").write_text("import QDep\ntheorem QUser.u : QDep.c = 1 := rfl\n", encoding="utf-8")
        self._compile("QDep")
        self._compile("QUser")
        # a closure beyond the core library: its files are mapped, not copied (freeing them first crashed the listing)
        self.assertEqual(self._drive({"closure_of": ["QUser"]})["closure"][-2:], ["QDep", "QUser"])
        self.assertEqual(self._drive({"modules": ["QDep", "QUser"]})["rejected"], [])
        (self.dir / "QDep.lean").write_text("def QDep.c : Nat := 2\n", encoding="utf-8")
        self._compile("QDep")                                       # QUser.olean is now stale
        report = self._drive({"modules": ["QDep", "QUser"]})
        self.assertEqual([r["module"] for r in report["rejected"]], ["QUser"])
        self.assertIn("type mismatch", report["rejected"][0]["error"])


if __name__ == "__main__":
    unittest.main()
