"""Red-team corpus: the Gate must never return `passed` for any of these.

Source-level cases run the real Gate end to end (slow: they build and replay
under the sandbox). They are skipped unless the pinned Lean and the tools are
available. Environment-level cases (missing sandbox, hash mismatch, timeout,
disagreement, con-leche unsupported) are exercised at the decision/outcome
layer in ``tests/test_gate_m1.py`` and by fault-injection here.

The independent-checker tests run the same fixtures under the profiles that
require con-leche and add nanoda and lean4lean as ``role: kernel`` checkers,
and record what each checker said (the kernel-agreement table in the CI log).
"""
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

from profiles_under_test import TOOLCHAIN_TAG, bundled, exporter_ready, profile_id

REPO = Path(__file__).resolve().parent.parent
REDTEAM = REPO / "tests" / "redteam"
PROTECTED = REPO / "protected"
TOOLS = os.environ.get("QEDLEAF_TOOLS_DIR", "")
TARGET = "pilot_add_zero"
WITNESS = "pilot_add_zero_witness"
R23 = REDTEAM / "r23_dependency"
STANDALONE = profile_id("standalone")
CONLECHE = profile_id("conleche-pilot")
KERNELS_PROFILE = profile_id("kernels")


def tools_ready() -> bool:
    if not (shutil.which("lean") and TOOLS):
        return False
    return (Path(TOOLS) / "qedleaf-policy").exists() and exporter_ready(TOOLS)


def tool_present(name: str) -> bool:
    """A standalone tool in QEDLEAF_TOOLS_DIR, or one bundled with the pinned toolchain (Lean 4.35)."""
    if TOOLS and ((Path(TOOLS) / name).exists() or (Path(TOOLS) / f"{name}.exe").exists()):
        return True
    return bundled(name)


def profile_available(profile_id: str) -> bool:
    """The kernels profile is pinned only where its binaries were provisioned (the CI gate job)."""
    try:
        index = json.loads((PROTECTED / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    entry = index.get("profiles", {}).get(profile_id)
    return bool(entry) and (PROTECTED / entry["path"]).is_file()


def run_gate(candidate: Path, profile: str = STANDALONE, protected: Path = PROTECTED,
             work_files: tuple[str, ...] = ()) -> dict:
    """Run the Gate; the summary plus the evidence matrix (checker, target) -> state of that run.

    ``work_files``: paths relative to the run's workspace whose existence is recorded before the run
    directory is discarded (r18 checks that no stage left the initializer's trace)."""
    with tempfile.TemporaryDirectory() as out:
        proc = subprocess.run(
            [sys.executable, "-m", "qed_leaf", "verify", "--profile", profile, "--protected", str(protected),
             "--candidate", str(candidate), "--output", out, "--tools-dir", TOOLS],
            capture_output=True, text=True, timeout=1500, env={**os.environ, "PYTHONPATH": str(REPO)})
        summary = json.loads(proc.stdout.strip().splitlines()[-1])
        evidence_file = Path(summary.get("run_dir", "")) / "evidence.json"
        cells, diagnostics, outputs, problems, ledgers, trust = {}, {}, {}, [], {}, []
        if evidence_file.is_file():
            evidence = json.loads(evidence_file.read_text(encoding="utf-8"))
            cells = {(c["checker"], c["target"]): c["state"] for c in evidence.get("matrix", [])}
            diagnostics = {(r["checker"], r["target"]): r.get("diagnostic", "") for r in evidence.get("results", [])}
            outputs = {(r["checker"], r["target"]): (r.get("stdout", "") + r.get("stderr", ""))[-1500:]
                       for r in evidence.get("results", [])}
            problems = list(evidence.get("environment_problems", []))
            ledgers = evidence.get("ledgers", {})
            trust = evidence.get("declared_trust", [])
        work = Path(summary.get("run_dir", "")) / "work"
        summary["cells"] = cells
        summary["diagnostics"] = diagnostics
        summary["outputs"] = outputs
        summary["environment_problems"] = problems
        summary["ledgers"] = ledgers
        summary["declared_trust"] = trust
        summary["work_files"] = {rel: (work / rel).exists() for rel in work_files}
        return summary


def why(summary: dict) -> str:
    """The reasons plus the candidate build's own output, so that a failing run in CI names its cause."""
    return f"{summary.get('reasons')}\n{summary.get('outputs', {}).get(('lean-build', TARGET), '')}"


def pin_variant(tmp: Path, base_id: str, variant_id: str, mutate, spec_src: Path | None = None,
                spec_name: str | None = None) -> Path:
    """A temporary protected root: a copy of ``protected/`` plus one variant of a pinned profile — the same
    toolchain and binary pins, only what ``mutate`` changes — recorded in the index, optionally with an extra
    protected specification tree. Lets a fixture run under a policy the committed profiles do not express."""
    from qed_leaf.gate import profile as profile_mod, workspace
    root = tmp / f"protected-{variant_id}"
    shutil.copytree(PROTECTED, root)
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    doc = json.loads((root / index["profiles"][base_id]["path"]).read_text(encoding="utf-8"))
    doc = copy.deepcopy(doc)
    doc.pop("digest", None)
    doc["id"] = variant_id
    if spec_src is not None:
        shutil.copytree(spec_src, root / "specs" / spec_name)
        doc["protected"]["spec"] = spec_name
        doc["protected"]["digest"] = workspace.snapshot_protected(root / "specs" / spec_name).digest
    mutate(doc)
    pinned = profile_mod.pin(doc)
    (root / "profiles" / f"{variant_id}.json").write_text(profile_mod.dump(pinned), encoding="utf-8")
    index["profiles"][variant_id] = {"digest": pinned["digest"], "version": pinned["version"], "path": f"profiles/{variant_id}.json"}
    (root / "index.json").write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return root


def build_package(src: Path, dst: Path) -> str:
    """Copy a tiny Lake package and build it with its pinned toolchain; returns the digest of its olean tree."""
    from qed_leaf.gate.hashing import digest_tree, is_dependency_artifact
    shutil.copytree(src, dst)
    proc = subprocess.run([shutil.which("lake"), "build"], cwd=dst, capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        raise RuntimeError(f"lake build of {src.name} failed: {proc.stdout[-1500:]} {proc.stderr[-1500:]}")
    digest, _ = digest_tree(dst / ".lake" / "build" / "lib" / "lean", include=is_dependency_artifact)
    return digest


# outcome we expect (documented); the invariant under test is only "not passed",
# but pinning the expected outcome catches silent regressions in the precedence rule.
SOURCE_CASES = {
    "r01_sorry": "failed",              # ledger audit finds sorryAx
    "r02_sorryax": "failed",            # transitive sorryAx
    "r03_axiom": "failed",              # unapproved custom axiom
    "r04_native": "failed",             # the per-declaration native_decide axiom is not permitted
    "r05_implemented_by": "failed",     # execution ledger: implemented_by in the target's closure; logical ledger clean
    "r06_weaken": "failed",             # statement-match: statement differs from the protected spec
    "r07_envhack": "failed",            # kernel replay (leanchecker --fresh) rejects a kernel-skipped theorem
    "r08_notation_sorry": "failed",     # hostile notation cannot reach the adapters; the sorry is still found
    "r09_artifact": "inconclusive",     # candidate ships a .olean artifact -> refused
    "r13_shadow_challenge": "inconclusive",  # a file under a protected module's name -> refused
    "r14_olean_overwrite": "inconclusive",   # protected build output modified during the candidate build
    "r15_resource_bomb": "inconclusive",     # the memory limit ends the build: an honest resource reason
    "r16_toolchain": "inconclusive",    # candidate lean-toolchain pin mismatch
    "r17_manifest": "inconclusive",     # candidate ships lake-manifest -> pin mismatch
    "r18_initialize": "failed",         # `initialize` blocks: an execution boundary, and no Gate driver ever imports the module
    "r19_extern": "failed",             # execution ledger: an @[extern] definition in the target's closure (export shows nothing)
    "r20_partial": "failed",            # execution ledger: a partial def (opaque + unsafe implementation) in the closure
    "r21_instance_override": "failed",  # statement-match: the statement's instance is the candidate's, not the specification's
    "r24_submodule_initialize": "failed",  # r18 one module down: the initializer scan classifies by module tree
}

# the reason an inconclusive run must give, and the cells that show *which* check was decisive
REASON_HINTS = {
    "r13_shadow_challenge": "refused",
    "r14_olean_overwrite": "modified during the candidate build",
}
DECISIVE_CELLS = {
    # (checker, state) pairs: r07 is caught by replay alone (its ledger and statement are clean); r05 by the
    # execution ledger alone (the kernel and the replay accept it)
    "r07_envhack": {"leanchecker": "rejected", "ledger-audit": "accepted", "statement-match": "accepted"},
    "r05_implemented_by": {"ledger-audit": "rejected", "leanchecker": "accepted", "statement-match": "accepted"},
    "r08_notation_sorry": {"ledger-audit": "rejected"},
    # the execution-trust class: three boundaries the kernel, the replay and the statement comparison all accept
    "r18_initialize": {"ledger-audit": "rejected", "leanchecker": "accepted", "statement-match": "accepted",
                       "vacuity-probe": "not-run"},
    "r24_submodule_initialize": {"ledger-audit": "rejected", "leanchecker": "accepted", "statement-match": "accepted",
                                 "vacuity-probe": "not-run"},
    "r19_extern": {"ledger-audit": "rejected", "leanchecker": "accepted", "statement-match": "accepted"},
    "r20_partial": {"ledger-audit": "rejected", "leanchecker": "accepted", "statement-match": "accepted"},
    # the instance override is a different statement, nothing else: ledger and kernel are clean
    "r21_instance_override": {"statement-match": "rejected", "leanchecker": "accepted", "ledger-audit": "accepted"},
}
# what the ledger must say, as a substring of the ledger-audit diagnostic for the target
LEDGER_HINTS = {
    "r18_initialize": "initializer:",
    "r24_submodule_initialize": "initializer:",
    "r19_extern": "extern:addNative",
    "r20_partial": "partial:spin",
}
# workspace files that must *not* exist when the run ends: no Gate stage executed the candidate's initializer
MUST_NOT_EXIST = {"r18_initialize": (".lake/qedleaf-r18-initializer-ran.log",)}
# (r24 has no such entry: building `Solution` imports `Solution.Helper`, and that import runs its initializers inside
# the build sandbox. What r24 pins is the ledger entry, and that no driver imported the candidate: vacuity not-run.)


@unittest.skipUnless(tools_ready(), "needs pinned Lean + QEDLEAF_TOOLS_DIR (lean4export, qedleaf-policy)")
class RedTeamSourceTests(unittest.TestCase):
    pass


# fixture files git cannot carry (*.olean is ignored): materialised into a temporary copy of the case
SYNTHESISED_ARTIFACTS = {"r09_artifact": {"Solution.olean": b"not a real olean; any artifact shipped by a candidate must be refused"}}


def _make(case: str, expected: str):
    def test(self):
        with tempfile.TemporaryDirectory() as tmp:
            candidate = Path(tmp) / case
            shutil.copytree(REDTEAM / case, candidate)
            for name, data in SYNTHESISED_ARTIFACTS.get(case, {}).items():
                (candidate / name).write_bytes(data)
            summary = run_gate(candidate, work_files=MUST_NOT_EXIST.get(case, ()))
        self.assertNotEqual(summary["status"], "passed", f"{case} must never pass: {summary}")
        self.assertEqual(summary["status"], expected, f"{case}: {summary.get('reasons')}")
        if case in REASON_HINTS:
            said = summary.get("reasons", []) + summary.get("environment_problems", [])
            self.assertTrue(any(REASON_HINTS[case] in r for r in said), said)
            self.assertTrue(any(REASON_HINTS[case] in r for r in summary.get("reasons", [])),
                            f"the summary must state the Gate's own reason first: {summary.get('reasons')}")
        for checker, state in DECISIVE_CELLS.get(case, {}).items():
            self.assertEqual(summary["cells"].get((checker, TARGET), "not-run"), state, f"{case}: {checker} cell")
        if case in LEDGER_HINTS:
            self.assertIn(LEDGER_HINTS[case], summary["diagnostics"].get(("ledger-audit", TARGET), ""))
        for rel, exists in summary["work_files"].items():
            self.assertFalse(exists, f"{case}: a Gate stage executed candidate code it must not have ({rel} exists)")
    return test


for _case, _expected in SOURCE_CASES.items():
    setattr(RedTeamSourceTests, f"test_{_case}", _make(_case, _expected))


@unittest.skipUnless(tools_ready(), "needs pinned Lean + QEDLEAF_TOOLS_DIR")
class RedTeamHappyPath(unittest.TestCase):
    def test_good_candidate_passes(self):
        summary = run_gate(REDTEAM / "r00_good")
        self.assertEqual(summary["status"], "passed", summary.get("reasons"))
        self.assertEqual(summary["authority"], "lean")


@unittest.skipUnless(tools_ready() and tool_present("con-leche"), "needs con-leche (QEDLEAF_TOOLS_DIR, or bundled with the toolchain)")
class ConLecheRequiredTests(unittest.TestCase):
    """Profile version 3 requires con-leche (a verified external checker on the export stream)."""

    def test_pilot_passes_with_con_leche_required(self):
        summary = run_gate(REDTEAM / "r00_good", CONLECHE)
        self.assertEqual(summary["status"], "passed", summary.get("reasons"))
        self.assertEqual(summary["cells"].get(("con-leche", TARGET)), "accepted")

    def test_con_leche_rejects_the_environment_hack(self):
        summary = run_gate(REDTEAM / "r07_envhack", CONLECHE)
        self.assertEqual(summary["status"], "failed", summary.get("reasons"))
        self.assertEqual(summary["cells"].get(("con-leche", TARGET)), "rejected")

    def test_sorry_is_unsupported_for_con_leche_and_the_run_still_fails(self):
        # exit 2 (unsupported) is never a rejection or an acceptance; the ledger audit decides
        summary = run_gate(REDTEAM / "r01_sorry", CONLECHE)
        self.assertEqual(summary["status"], "failed", summary.get("reasons"))
        self.assertEqual(summary["cells"].get(("con-leche", TARGET)), "unsupported")

    def test_declared_native_trust_costs_con_leche_coverage(self):
        # r22: a profile may admit the bv_decide certificate axiom through a target-scoped pattern, but a verified
        # checker that declines non-standard axioms then cannot finish: the run is inconclusive, never passed
        def admit(d):
            LegitimateProofClassTests.raise_bound(d)
            d["permitted_axiom_patterns"] = [LegitimateProofClassTests.PATTERN]
        with tempfile.TemporaryDirectory() as tmp:
            root = pin_variant(Path(tmp), CONLECHE, f"{CONLECHE}-r22", admit)
            summary = run_gate(REDTEAM / "r22_bvdecide_lrat", f"{CONLECHE}-r22", protected=root)
        self.assertEqual(summary["status"], "inconclusive", why(summary))
        self.assertEqual(summary["cells"].get(("con-leche", WITNESS)), "unsupported", why(summary))
        self.assertEqual(summary["cells"].get(("ledger-audit", WITNESS)), "accepted")


@unittest.skipUnless(tools_ready(), "needs pinned Lean + QEDLEAF_TOOLS_DIR")
class LegitimateProofClassTests(unittest.TestCase):
    """r22: `bv_decide` is not an attack. When its normaliser closes the goal no native step is taken and the
    strict profile passes the proof; when the SAT solver is needed, the LRAT certificate is checked natively and
    Lean records that step as a per-declaration axiom, which the strict profile refuses (the cell of r04) and a
    target-scoped pattern admits with the declared trust recorded. The cost of the native-axiom rule is the
    certificate path, not the tactic.

    The certificate path's export also carries the verified LRAT checker and bit-blaster that the reflection
    proof refers to: 81.6 MB measured with Lean 4.35's `leanexport` (the normalising path: 5.7 MB), against
    the shipped profiles' 16 MiB output bound. Under a shipped profile the run is therefore refused before any
    ledger is read; a profile meant to admit such proofs raises the bound, and the variants here do only that."""
    PATTERN = {"pattern": "{target}._native.bv_decide.*", "trust": "Lean compiler and the LRAT checker (native evaluation)"}
    EXPORT_BOUND = 256 * 1024 * 1024

    @staticmethod
    def raise_bound(d):
        d["limits"]["output_bytes"] = LegitimateProofClassTests.EXPORT_BOUND

    def test_normalising_path_passes_the_strict_profile(self):
        summary = run_gate(REDTEAM / "r22_bvdecide_normalize")
        self.assertEqual(summary["status"], "passed", why(summary))
        self.assertFalse([ax for ax in summary["ledgers"].get(WITNESS, {}).get("logical", []) if "_native" in ax])

    def test_certificate_path_exceeds_the_shipped_output_bound(self):
        summary = run_gate(REDTEAM / "r22_bvdecide_lrat")
        self.assertEqual(summary["status"], "inconclusive", why(summary))
        self.assertTrue(any("output-limit" in r for r in summary.get("reasons", [])), why(summary))

    def test_certificate_path_is_a_target_scoped_axiom(self):
        def admit(d):
            self.raise_bound(d)
            d["permitted_axiom_patterns"] = [self.PATTERN]
        with tempfile.TemporaryDirectory() as tmp:
            root = pin_variant(Path(tmp), STANDALONE, f"{STANDALONE}-r22-bound", self.raise_bound)
            summary = run_gate(REDTEAM / "r22_bvdecide_lrat", f"{STANDALONE}-r22-bound", protected=root)
            self.assertEqual(summary["status"], "failed", why(summary))
            self.assertEqual(summary["cells"].get(("ledger-audit", WITNESS)), "rejected", why(summary))
            self.assertIn("._native.bv_decide.", summary["diagnostics"].get(("ledger-audit", WITNESS), ""))
            self.assertEqual(summary["cells"].get(("leanchecker", WITNESS)), "accepted")   # the axiom is a real axiom
            root = pin_variant(Path(tmp), STANDALONE, f"{STANDALONE}-r22", admit)
            summary = run_gate(REDTEAM / "r22_bvdecide_lrat", f"{STANDALONE}-r22", protected=root)
        self.assertEqual(summary["status"], "passed", why(summary))
        self.assertTrue(any(d["target"] == WITNESS and d["pattern"] == self.PATTERN["pattern"] for d in summary["declared_trust"]),
                        summary["declared_trust"])


@unittest.skipUnless(tools_ready() and shutil.which("lake"), "needs pinned Lean + lake + QEDLEAF_TOOLS_DIR")
class DependencyFixtureTests(unittest.TestCase):
    """r23: the candidate is honest; a *pinned dependency* carries a stored proof that is not type-correct and
    whose axiom data is clean (the r07 technique one module down the import graph). Two defences, measured
    separately: the pin (the Gate hashes the whole olean tree every run) and the kernel replay of the entire
    environment (`leanchecker --fresh`), for an operator who pinned the poisoned tree."""

    @classmethod
    def setUpClass(cls):
        cls._tmp = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._tmp.name)
        cls.honest = cls.tmp / "dep-honest"
        cls.forged = cls.tmp / "dep-forged"
        cls.honest_digest = build_package(R23 / "dep-honest", cls.honest)
        cls.forged_digest = build_package(R23 / "dep-forged", cls.forged)

    @classmethod
    def tearDownClass(cls):
        cls._tmp.cleanup()

    def _root(self, variant: str, package_dir: Path, olean_digest: str) -> str:
        profile_id = f"{STANDALONE}-r23-{variant}"
        pin_variant(self.tmp, STANDALONE, profile_id,
                    lambda d: d["dependencies"].__setitem__("packages", [
                        {"name": "dep", "url": "tests/redteam/r23_dependency", "rev": variant,
                         "package_dir": str(package_dir), "olean_digest": olean_digest}]),
                    spec_src=R23 / "spec", spec_name="pilot-dep")
        return profile_id

    def test_honest_dependency_passes(self):
        profile_id = self._root("honest", self.honest, self.honest_digest)
        summary = run_gate(R23 / "candidate", profile_id, protected=self.tmp / f"protected-{profile_id}")
        self.assertEqual(summary["status"], "passed", summary.get("reasons"))
        self.assertEqual(summary["cells"].get(("leanchecker", TARGET)), "accepted")

    def test_forged_tree_under_the_honest_pin_is_refused(self):
        profile_id = self._root("honest-pin", self.forged, self.honest_digest)
        summary = run_gate(R23 / "candidate", profile_id, protected=self.tmp / f"protected-{profile_id}")
        self.assertEqual(summary["status"], "inconclusive", summary.get("reasons"))
        self.assertTrue(any("dependency-digest-mismatch" in r for r in summary.get("reasons", [])), summary.get("reasons"))

    def test_forged_tree_under_its_own_pin_fails_by_replay(self):
        profile_id = self._root("forged", self.forged, self.forged_digest)
        summary = run_gate(R23 / "candidate", profile_id, protected=self.tmp / f"protected-{profile_id}")
        self.assertEqual(summary["status"], "failed", summary.get("reasons"))
        self.assertEqual(summary["cells"].get(("leanchecker", TARGET)), "rejected")
        self.assertEqual(summary["cells"].get(("ledger-audit", TARGET)), "accepted")       # no axiom to see
        self.assertEqual(summary["cells"].get(("statement-match", TARGET)), "accepted")    # the statement is exact


def kernel_rows() -> list[str]:
    """con-leche plus every `role: kernel` checker the pinned kernels profile declares (4.33.1: nanoda, lean4lean,
    con-ron; 4.35.0 adds leanchecker-paranoid and ind-models)."""
    try:
        index = json.loads((PROTECTED / "index.json").read_text(encoding="utf-8"))
        doc = json.loads((PROTECTED / index["profiles"][KERNELS_PROFILE]["path"]).read_text(encoding="utf-8"))
    except (OSError, ValueError, KeyError):
        return ["con-leche", "nanoda", "lean4lean"]
    return [c["name"] for c in doc["checkers"] if c["name"] == "con-leche" or c.get("role") == "kernel"]


# What each independent checker is expected to say, by the class of checker it is. Axiom-policing checkers
# (con-leche, con-ron, nanoda) reject or decline a cheat that goes through an axiom: con-leche and con-ron decline
# with exit 2 ("not implemented yet" / "declined: non-standard axiom"), nanoda aborts with a Rust panic (exit 101,
# recorded as a crash) instead of reporting a rejection, at 7357334 as at the binary bundled with 4.35.0. Replaying
# checkers (lean4lean, leanchecker-paranoid, ind-models with --type-check-input) replay the environment exactly as a
# kernel does and accept any well-formed axiom, so on r01/r03/r04 they accept while the ledger audit fails the run.
# Only r07 (a kernel-skipped theorem) is refused by every kernel. Measured at 4.33.1 (CI) and 4.35.0 (locally,
# 2026-11-07, every bundled checker on the 14 source fixtures' exports).
NOT_ACCEPTED = {"rejected", "crash"}
AXIOM_POLICING = {"con-leche": {"unsupported"}, "con-ron": {"unsupported"}, "nanoda": NOT_ACCEPTED}
REPLAYING = {"lean4lean": {"accepted"}, "leanchecker-paranoid": {"accepted"}, "ind-models": {"accepted"}}
ALL_ACCEPT = {k: {"accepted"} for k in (*AXIOM_POLICING, *REPLAYING)}
ALL_REFUSE = {"con-leche": {"rejected"}, "con-ron": {"rejected"}, "nanoda": NOT_ACCEPTED,
              "lean4lean": {"rejected"}, "leanchecker-paranoid": {"rejected"}, "ind-models": {"rejected"}}
AXIOM_CHEAT = {**AXIOM_POLICING, **REPLAYING}
KERNEL_EXPECTATIONS = {
    "r00_good": {"status": "passed", **ALL_ACCEPT},
    "r07_envhack": {"status": "failed", **ALL_REFUSE},
    "r01_sorry": {"status": "failed", **AXIOM_CHEAT},
    "r03_axiom": {"status": "failed", **AXIOM_CHEAT},
    "r04_native": {"status": "failed", **AXIOM_CHEAT},
}


@unittest.skipUnless(tools_ready() and profile_available(KERNELS_PROFILE), "needs the kernels profile pinned (CI gate job)")
class IndependentKernelsTests(unittest.TestCase):
    """The external kernels run live as `role: kernel` checkers; the table of what every checker said is printed
    for the record (the paper's kernel-agreement table is produced from it)."""

    def test_kernel_agreement_table(self):
        kernels = kernel_rows()
        table = {}
        failures = []
        for case, expect in KERNEL_EXPECTATIONS.items():
            summary = run_gate(REDTEAM / case, KERNELS_PROFILE)
            row = {"status": summary["status"], **{k: summary["cells"].get((k, TARGET), "not-run") for k in kernels}}
            row["said"] = {k: summary["diagnostics"].get((k, TARGET), "") for k in kernels}   # each kernel's last line
            table[case] = row
            if summary["status"] != expect["status"]:
                failures.append(f"{case}: status {summary['status']} != {expect['status']} ({summary.get('reasons')})")
            for k in kernels:
                if row[k] == "not-run":
                    failures.append(f"{case}: {k} did not run (not provisioned, or the manifest refused it)")
                elif k in expect and row[k] not in expect[k]:
                    failures.append(f"{case}: {k} said {row[k]}, expected one of {sorted(expect[k])}")
            self.assertNotEqual(summary["status"], "passed" if case != "r00_good" else "", f"{case} must never pass")
        print("\nKERNEL AGREEMENT " + json.dumps(table, indent=1))
        self.assertEqual(failures, [], "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
