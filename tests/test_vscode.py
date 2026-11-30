"""VS Code integration (Levels 1 and 2): Lean message parsing, declaration location, editor diagnostics,
the problem matcher, `qed-leaf vscode init` / `deps pin`, and one live run end to end."""
from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from qed_leaf import diagnostics
from qed_leaf.analyze import load_policy_for_run, resolve_dependencies, theorem_names
from qed_leaf.cli import main
from qed_leaf.integrations import vscode
from qed_leaf.model import is_internal_name, validate_policy
from qed_leaf.worker import dependency_digest, parse_lean_messages, snapshot

LIVE = shutil.which("lean") is not None and os.environ.get("QEDLEAF_LIVE", "1") != "0"
MATCHER = re.compile(vscode.PROBLEM_PATTERN)


class LeanMessageTests(unittest.TestCase):
    def test_messages_codes_and_continuations(self):
        log = ("Sub\\B.lean:3:8: warning: declaration uses `sorry`\n"
               "A.lean:7:2: error(lean.synthInstanceFailed): failed to synthesize\n"
               "  HAdd Nat String ?m\n"
               "\n"
               "A.lean:9:0: info: 2\n")
        msgs = parse_lean_messages(log)
        self.assertEqual([(m["file"], m["line"], m["col"], m["severity"], m["code"]) for m in msgs],
                         [("Sub/B.lean", 3, 8, "warning", None), ("A.lean", 7, 2, "error", "lean.synthInstanceFailed"),
                          ("A.lean", 9, 0, "info", None)])
        self.assertEqual(msgs[1]["message"], "failed to synthesize HAdd Nat String ?m")

    def test_noise_before_the_first_message_is_ignored(self):
        self.assertEqual(parse_lean_messages("some banner\nno messages here\n"), [])


class LocateTests(unittest.TestCase):
    FILES = {"Proj/A.lean": "namespace RQ.Cert\n\n@[simp] theorem policy_threshold : 1 = 1 := rfl\n"
                            "private theorem hidden (n : Nat) : n = n := rfl\nend RQ.Cert\n",
             "Proj/B.lean": "theorem policy_threshold' : True := trivial\ntheorem top: True := trivial\n"}

    def test_qualified_name_found_through_its_namespace(self):
        self.assertEqual(diagnostics.locate(self.FILES, "Proj.A", "RQ.Cert.policy_threshold"), ("Proj/A.lean", 3, 17))
        self.assertEqual(diagnostics.locate(self.FILES, "Proj.A", "RQ.Cert.hidden"), ("Proj/A.lean", 4, 17))

    def test_names_are_matched_whole(self):
        # `policy_threshold'` must not be reported at `policy_threshold`, nor the reverse
        self.assertEqual(diagnostics.locate(self.FILES, None, "policy_threshold'"), ("Proj/B.lean", 1, 9))
        self.assertEqual(diagnostics.locate(self.FILES, None, "top"), ("Proj/B.lean", 2, 9))
        self.assertIsNone(diagnostics.locate(self.FILES, None, "absent"))


def _row(target, check, status, evidence=None):
    return {"target": target, "check": check, "status": status, "evidence": evidence or {}}


class DiagnosticsTests(unittest.TestCase):
    FILES = {"Demo.lean": "namespace Demo\n\ntheorem helper : 1 = 1 := sorry\n\ntheorem main_thm : 1 = 1 := helper\n\n"
                          "theorem clean : 2 = 2 := rfl\n\ntheorem native : 10 < 20 := by native_decide\n\nend Demo\n"}

    def report(self, worker_status="passed"):
        checks = []
        for t in ("Demo.helper", "Demo.main_thm"):
            checks += [_row(t, "lean-build", "passed"), _row(t, "sorry-free", "failed"),
                       _row(t, "axiom-policy", "failed", {"forbidden": ["sorryAx"]})]
        checks += [_row("Demo.clean", "lean-build", "passed"), _row("Demo.clean", "sorry-free", "passed")]
        checks += [_row("Demo.native", "sorry-free", "passed"),
                   _row("Demo.native", "axiom-policy", "failed", {"forbidden": ["Demo.native._native.native_decide.ax_1_1"]})]
        return {"status": "failed", "worker": {"status": worker_status, "reason": None},
                "facts": [{"name": n, "module": "Demo"} for n in ("Demo.helper", "Demo.main_thm", "Demo.clean", "Demo.native")],
                "checks": checks,
                "lean_messages": [{"file": "Demo.lean", "line": 3, "col": 8, "severity": "warning", "code": None,
                                   "message": "declaration uses `sorry`"}]}

    def test_one_entry_per_failing_theorem_plus_the_sorry_site(self):
        root = Path(tempfile.gettempdir()) / "proj"
        out = diagnostics.build(self.report(), root, self.FILES)
        where = {(d["line"], d["severity"]): d["message"] for d in out}
        self.assertEqual(sorted(where), [(3, "error"), (3, "warning"), (5, "error"), (9, "error")])
        self.assertIn("theorem Demo.helper depends on `sorry`", where[(3, "error")])
        self.assertNotIn("non-permitted", where[(3, "error")])            # sorryAx is reported once, as sorry
        self.assertIn("`sorry` is here", where[(3, "warning")])
        self.assertIn("non-permitted axiom(s): Demo.native._native.native_decide.ax_1_1", where[(9, "error")])
        self.assertTrue(all(d["file"] == str(root.resolve() / "Demo.lean") for d in out))
        self.assertFalse(any("clean" in d["message"] for d in out))       # a passing theorem is silent
        self.assertEqual(next(d["col"] for d in out if d["severity"] == "warning"), 9)   # Lean columns are 0-based

    def test_build_errors_surface_only_when_the_build_failed(self):
        rep = self.report()
        rep["lean_messages"].append({"file": "Demo.lean", "line": 1, "col": 0, "severity": "error", "code": None,
                                     "message": "unknown identifier"})
        self.assertFalse(any(d["message"].startswith("Lean:") for d in diagnostics.build(rep, Path("."), self.FILES)))
        rep["worker"]["status"] = "inconclusive"
        self.assertTrue(any(d["message"] == "Lean: unknown identifier" for d in diagnostics.build(rep, Path("."), self.FILES)))

    def test_an_inconclusive_run_is_never_silent(self):
        rep = {"status": "inconclusive", "reason": "dependency digest mismatch for mathlib", "checks": [], "facts": []}
        out = diagnostics.build(rep, Path("."), self.FILES)
        self.assertEqual(len(out), 1)
        self.assertIn("dependency digest mismatch", out[0]["message"])
        line = diagnostics.summary_line({"status": "inconclusive", "report": "ab" * 32, "report_doc": rep})
        self.assertIn("QED_LEAF INCONCLUSIVE: 0/0 theorems passed", line)
        self.assertIn("pin dependencies", line)

    def test_undecided_target_is_a_warning_with_the_reason(self):
        rep = {"status": "inconclusive", "worker": {"status": "inconclusive", "reason": "Lean timed out"},
               "facts": [], "checks": [_row("Demo.clean", "lean-build", "inconclusive")]}
        out = diagnostics.build(rep, Path("."), self.FILES)
        self.assertEqual((out[0]["line"], out[0]["severity"]), (7, "warning"))
        self.assertIn("could not be decided: Lean timed out", out[0]["message"])

    def test_lines_match_the_problem_matcher_including_windows_paths(self):
        for path in (r"C:\Users\me\proj\Demo.lean", "/home/me/proj/Demo.lean"):
            d = {"file": path, "line": 5, "col": 9, "severity": "error", "message": "QED_LEAF: theorem x: y depends on `sorry`"}
            m = MATCHER.match(diagnostics.format_line(d))
            self.assertIsNotNone(m)
            self.assertEqual(m.groups(), (path, "5", "9", "error", d["message"]))

    def test_summary_counts_theorems_not_checks(self):
        rep = self.report()
        line = diagnostics.summary_line({"status": "failed", "report": "f" * 64, "report_doc": rep})
        self.assertTrue(line.startswith("QED_LEAF FAILED: 1/4 theorems passed"), line)
        self.assertIsNone(MATCHER.match(line))                          # the summary is not itself a problem


class AllTheoremsTests(unittest.TestCase):
    def test_internal_names(self):
        for n in ("Demo._proof_1", "Demo.f.match_1", "Demo.f.eq_1", "Demo.f.eq_def", "_private.Demo.0.x", "Demo.x._simp_1"):
            self.assertTrue(is_internal_name(n), n)
        for n in ("Demo.helper", "match_lemma", "Demo.eq_of_sub", "card_le_αβ"):
            self.assertFalse(is_internal_name(n), n)

    def test_theorems_of_the_snapshot_only(self):
        facts = [{"name": "Demo.a", "kind": "theorem", "module": "Demo"},
                 {"name": "Demo.f", "kind": "definition", "module": "Demo"},
                 {"name": "Demo._proof_1", "kind": "theorem", "module": "Demo"},
                 {"name": "Nat.add_comm", "kind": "theorem", "module": "Init.Core"},
                 {"name": "Sub.b", "kind": "theorem", "module": "Sub.B"}]
        self.assertEqual(theorem_names({"facts": facts}, {"Demo.lean": "", "Sub/B.lean": ""}), ["Demo.a", "Sub.b"])

    def test_empty_targets_only_with_all_theorems(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "policy.json"
            p.write_text(json.dumps(vscode.policy_doc(Path(t), None)), encoding="utf-8")
            self.assertEqual(load_policy_for_run(p, True)["targets"], [])
            with self.assertRaises(ValueError):
                load_policy_for_run(p, False)
            doc = json.loads(p.read_text(encoding="utf-8"))
            doc["permitted_axioms"].append("sorryAx")                     # every other rule still applies
            p.write_text(json.dumps(doc), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_policy_for_run(p, True)


def _fake_project(root: Path) -> None:
    (root / "lean-toolchain").write_text("leanprover/lean4:v4.34.0\n", encoding="utf-8")
    (root / "Proj").mkdir()
    (root / "Proj" / "A.lean").write_text("theorem a : True := trivial\n", encoding="utf-8")
    (root / "lakefile.lean").write_text("import Lake\nopen Lake DSL\npackage proj\n", encoding="utf-8")
    for lib, name in ((root / ".lake" / "packages" / "batteries" / ".lake" / "build" / "lib" / "lean", "Batteries.olean"),
                      (root / ".lake" / "build" / "lib" / "lean", "Proj.olean")):
        lib.mkdir(parents=True)
        (lib / name).write_bytes(b"olean " + name.encode())
        (lib / name.replace(".olean", ".ilean")).write_bytes(b"{}")
    (root / ".lake" / "packages" / "batteries" / "Batteries.lean").write_text("theorem huge : True := trivial\n",
                                                                               encoding="utf-8")
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")


class VSCodeInitTests(unittest.TestCase):
    def test_init_writes_a_valid_policy_and_tasks(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            _fake_project(root)
            (root / ".gitignore").write_text("build/", encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["vscode", "init", str(root)]), 0)
            self.assertIn("tasks.json", out.getvalue())
            policy = json.loads((root / vscode.POLICY_FILE).read_text(encoding="utf-8"))
            self.assertEqual(policy["toolchain"], "leanprover/lean4:v4.34.0")
            self.assertEqual([(d["name"], d["root"]) for d in policy["dependencies"]],
                             [("batteries", ".lake/packages/batteries/.lake/build/lib/lean"),
                              ("project-build", ".lake/build/lib/lean")])
            for dep in resolve_dependencies(policy, root):
                self.assertEqual(dep["digest"], dependency_digest(Path(dep["root"]), None)[0])
            validate_policy({**policy, "targets": ["a"]})
            tasks = json.loads((root / ".vscode" / "tasks.json").read_text(encoding="utf-8"))
            labels = [task["label"] for task in tasks["tasks"]]
            self.assertEqual(labels, ["QED_LEAF: verify current file", "QED_LEAF: verify project",
                                      "QED_LEAF: pin dependencies (after lake build)"])
            current = tasks["tasks"][0]
            self.assertEqual(current["problemMatcher"]["pattern"]["regexp"], vscode.PROBLEM_PATTERN)
            self.assertEqual(current["problemMatcher"]["fileLocation"], "absolute")
            self.assertEqual(current["args"][-2:], ["--include", "${relativeFile}"])
            self.assertIn("--all-theorems", current["args"])
            self.assertEqual(Path(current["command"]), Path(sys.executable))
            self.assertEqual((root / ".gitignore").read_text(encoding="utf-8"), "build/\n.qed-leaf/\n")

    def test_init_never_overwrites_without_force(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / ".vscode").mkdir()
            (root / ".vscode" / "tasks.json").write_text('{"version": "2.0.0", "tasks": []}', encoding="utf-8")
            (root / vscode.POLICY_FILE).write_text('{"mine": true}', encoding="utf-8")
            (root / ".gitignore").write_text(".qed-leaf/\n", encoding="utf-8")
            result = vscode.init(root)
            self.assertEqual((root / ".vscode" / "tasks.json").read_text(encoding="utf-8"), '{"version": "2.0.0", "tasks": []}')
            self.assertEqual((root / vscode.POLICY_FILE).read_text(encoding="utf-8"), '{"mine": true}')
            self.assertTrue((root / ".vscode" / "qed-leaf.tasks.json").is_file())
            self.assertEqual(len(result["kept"]), 2)
            self.assertEqual((root / ".gitignore").read_text(encoding="utf-8"), ".qed-leaf/\n")   # not added twice
            vscode.init(root, force=True)
            self.assertIn("QED_LEAF: verify project", (root / ".vscode" / "tasks.json").read_text(encoding="utf-8"))
            self.assertEqual(json.loads((root / vscode.POLICY_FILE).read_text(encoding="utf-8"))["targets"], [])

    def test_pin_follows_a_rebuild(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            _fake_project(root)
            vscode.init(root)
            self.assertEqual(vscode.pin(root)["changed"], [])
            olean = root / ".lake" / "build" / "lib" / "lean" / "Proj.olean"
            olean.write_bytes(b"rebuilt by lake")
            with contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(main(["deps", "pin", "--project", str(root)]), 0)
            self.assertIn("changed: project-build", out.getvalue())
            policy = json.loads((root / vscode.POLICY_FILE).read_text(encoding="utf-8"))
            dep = next(d for d in policy["dependencies"] if d["name"] == "project-build")
            self.assertEqual(dep["digest"], dependency_digest(olean.parent, None)[0])


class SnapshotTests(unittest.TestCase):
    def test_project_root_snapshot_skips_lake_git_and_lakefile(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            _fake_project(root)
            out = root / ".qed-leaf"                  # the tasks' output directory: cached oleans, earlier runs' sources
            (out / "cache" / "olean").mkdir(parents=True)
            (out / "cache" / "olean" / "k.olean").write_bytes(b"cached")
            (out / "runs" / "r1" / "Proj").mkdir(parents=True)
            (out / "runs" / "r1" / "Proj" / "A.lean").write_text("theorem a : True := trivial\n", encoding="utf-8")
            report: dict = {}
            files = snapshot(root, report=report)
            self.assertEqual(sorted(files), ["Proj/A.lean"])
            self.assertIn(".lake/", report["ignored"])
            self.assertIn(".git/", report["ignored"])
            self.assertIn(".qed-leaf/", report["ignored"])
            self.assertIn("lakefile.lean", report["ignored"])

    def test_windows_relative_file_include(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            _fake_project(root)
            (root / "Proj" / "B.lean").write_text("theorem b : True := trivial\n", encoding="utf-8")
            self.assertEqual(sorted(snapshot(root, include=["Proj\\B.lean"])), ["Proj/B.lean"])

    def test_nested_lake_project_build_tree_is_skipped(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            _fake_project(root)
            nested = root / "Other" / ".lake" / "build" / "lib" / "lean"
            nested.mkdir(parents=True)
            (nested / "Other.olean").write_bytes(b"nested build")
            (root / "Other" / "B.lean").write_text("theorem b : True := trivial\n", encoding="utf-8")
            report: dict = {}
            files = snapshot(root, report=report)
            self.assertEqual(sorted(files), ["Other/B.lean", "Proj/A.lean"])
            self.assertIn("Other/.lake/", report["ignored"])
            self.assertEqual(report["refused"], [])

    def test_build_artifacts_outside_lake_are_still_refused(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "A.lean").write_text("theorem a : True := trivial\n", encoding="utf-8")
            (root / "A.olean").write_bytes(b"planted")
            with self.assertRaises(ValueError):
                snapshot(root)


@unittest.skipUnless(LIVE, "needs the pinned Lean on PATH")
class DiagnosticsLiveTests(unittest.TestCase):
    """The whole Level 2 path on real Lean output: all theorems found, each failure on its own line, the
    `sorry` site reported where it is, the clean theorem silent, the same diagnostics from a warm cache."""

    SOURCE = DiagnosticsTests.FILES["Demo.lean"]

    def run_cli(self, root: Path, *extra: str) -> tuple[int, list[str]]:
        with contextlib.redirect_stdout(io.StringIO()) as out:
            code = main(["analyze", "--source", str(root), "--policy", str(root / vscode.POLICY_FILE),
                         "--output", str(root / ".qed-leaf"), "--local-trust", "--all-theorems",
                         "--format", "diagnostics", "--timeout", "300", *extra])
        return code, out.getvalue().splitlines()

    def test_diagnostics_end_to_end(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "lean-toolchain").write_text("leanprover/lean4:v4.33.1\n", encoding="utf-8")
            (root / "Demo.lean").write_text(self.SOURCE, encoding="utf-8")
            vscode.init(root)
            code, lines = self.run_cli(root)
            self.assertEqual(code, 2, lines)
            *problems, summary = lines
            self.assertTrue(summary.startswith("QED_LEAF FAILED: 1/4 theorems passed"), lines)
            parsed = [MATCHER.match(line) for line in problems]
            self.assertTrue(all(parsed), problems)
            found = sorted((int(m[2]), m[4]) for m in parsed)
            self.assertEqual(found, [(3, "error"), (3, "warning"), (5, "error"), (9, "error")], problems)
            self.assertTrue(all(Path(m[1]) == root.resolve() / "Demo.lean" for m in parsed))
            by_line = {(int(m[2]), m[4]): m[5] for m in parsed}
            self.assertIn("Demo.main_thm depends on `sorry`", by_line[(5, "error")])
            self.assertIn("non-permitted axiom(s): Demo.native.", by_line[(9, "error")])
            self.assertIn("`sorry` is here", by_line[(3, "warning")])
            warm_code, warm = self.run_cli(root)
            self.assertEqual((warm_code, warm[:-1]), (code, problems))     # cached oleans keep Lean's messages

    def test_current_file_task_shape(self):
        with tempfile.TemporaryDirectory() as t:
            root = Path(t)
            (root / "Sub").mkdir()
            (root / "Sub" / "Good.lean").write_text("theorem good (n : Nat) : n + 0 = n := Nat.add_zero n\n", encoding="utf-8")
            (root / "Bad.lean").write_text("theorem bad : False := sorry\n", encoding="utf-8")
            vscode.init(root)
            code, lines = self.run_cli(root, "--include", "Sub\\Good.lean")   # ${relativeFile} on Windows
            self.assertEqual(code, 0, lines)
            self.assertEqual(len(lines), 1, lines)                          # Bad.lean is not part of this run
            self.assertTrue(lines[0].startswith("QED_LEAF PASSED: 1/1 theorems passed"), lines)


if __name__ == "__main__":
    unittest.main()
