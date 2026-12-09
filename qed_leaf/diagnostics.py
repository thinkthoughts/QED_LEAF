"""Editor diagnostics: turn an analyzer report into `file:line:col: severity: message` lines.

This is the format VS Code's problem matchers (and most editors and CI annotators) understand, so a
QED_LEAF run becomes clickable entries in the Problems panel. Two kinds of entries are produced:

* one per target theorem that did not pass, placed on the theorem's declaration, saying *why*
  (depends on `sorry`, uses a non-permitted axiom, wrong statement, not found, could not be decided);
* Lean's own `declaration uses 'sorry'` warnings — the places where the `sorry` actually is, which is
  usually not the theorem that fails (a main theorem fails because a lemma it uses contains the `sorry`)
  — and, when the build itself failed, Lean's errors, so an *inconclusive* verdict comes with its reason.

Lines are absolute paths with 1-based line and column numbers. Nothing here influences a verdict.
"""
from __future__ import annotations

import re
from pathlib import Path

DECL_PREFIX = (r"^[ \t]*(?:@\[[^\]\n]*\][ \t]*)?(?:(?:private|protected|noncomputable|nonrec|unsafe|partial)[ \t]+)*"
               r"(?:theorem|lemma|def|abbrev|instance|axiom|opaque)[ \t]+")
STANDARD_AXIOMS = ("propext", "Quot.sound", "Classical.choice")


def locate(files: dict[str, str], module: str | None, name: str) -> tuple[str, int, int] | None:
    """(relative path, 1-based line, 1-based column of the name) of a declaration, or None.

    Lean reports fully qualified names (`Example.ArithmeticCertificate.costTotal_le_limit`) while the source
    may declare `costTotal_le_limit` inside `namespace Example.ArithmeticCertificate`, so successively
    shorter suffixes of the name are tried, in the declaring module's file first.
    """
    preferred = module.replace(".", "/") + ".lean" if module else None
    paths = ([preferred] if preferred in files else []) + sorted(p for p in files if p != preferred)
    parts = name.split(".")
    variants = [".".join(parts[i:]) for i in range(len(parts))]
    for variant in variants:
        pattern = re.compile(DECL_PREFIX + "(" + re.escape(variant) + r")(?=[\s:({\[]|$)", re.M)
        for path in paths:
            m = pattern.search(files[path])
            if m:
                line = files[path].count("\n", 0, m.start(1)) + 1
                col = m.start(1) - (files[path].rfind("\n", 0, m.start(1)) + 1) + 1
                return path, line, col
    return None


def _reasons(checks: dict[str, dict], worker_reason: str | None) -> tuple[str, list[str]]:
    """(severity, reasons) for one target from its check rows."""
    reasons: list[str] = []
    failed = {k: v for k, v in checks.items() if v["status"] == "failed"}
    undecided = {k: v for k, v in checks.items() if v["status"] not in ("passed", "failed")}
    if "sorry-free" in failed:
        reasons.append("depends on `sorry` (sorryAx is in its axiom closure)")
    if "axiom-policy" in failed:
        ev = failed["axiom-policy"]["evidence"] if isinstance(failed["axiom-policy"]["evidence"], dict) else {}
        others = [a for a in ev.get("forbidden", []) if a != "sorryAx"]
        if others:
            reasons.append("uses non-permitted axiom(s): " + ", ".join(others))
    if "target-exists" in failed:
        reasons.append("is not a theorem of the snapshot")
    for check in ("statement-match", "definition-hole", "protected-audit", "vacuity-probe"):
        if check in failed:
            ev = failed[check]["evidence"]
            detail = ev.get("detail") if isinstance(ev, dict) else ev
            reasons.append(f"{check}: {detail if isinstance(detail, str) else 'failed'}")
    if undecided and not failed:
        reasons.append("could not be decided" + (f": {worker_reason}" if worker_reason else ""))
    return ("error" if failed else "warning"), reasons


def build(report: dict, source_root: Path, files: dict[str, str]) -> list[dict]:
    """Diagnostics for a report produced by ``qed_leaf.analyze.run_analysis``."""
    source_root = Path(source_root).resolve()
    facts = {f["name"]: f for f in report.get("facts", [])}
    worker_reason = (report.get("worker") or {}).get("reason") or report.get("reason")
    by_target: dict[str, dict[str, dict]] = {}
    for row in report.get("checks", []):
        by_target.setdefault(row["target"], {})[row["check"]] = row
    first = sorted(files)[0] if files else None
    out: list[dict] = []
    for target, checks in sorted(by_target.items()):
        if all(row["status"] == "passed" for row in checks.values()):
            continue
        severity, reasons = _reasons(checks, worker_reason)
        loc = locate(files, facts.get(target, {}).get("module"), target)
        path, line, col = loc if loc else (first, 1, 1)
        if path is None:
            continue
        out.append({"file": str(source_root / path), "line": line, "col": col, "severity": severity,
                    "message": f"QED_LEAF: theorem {target} " + "; ".join(reasons)})
    build_failed = (report.get("worker") or {}).get("status") not in (None, "passed")
    for m in report.get("lean_messages", []):
        is_sorry_site = m["severity"] == "warning"
        if not is_sorry_site and not build_failed:
            continue
        out.append({"file": str(source_root / m["file"]), "line": m["line"], "col": m["col"] + 1,
                    "severity": "warning" if is_sorry_site else "error",
                    "message": ("QED_LEAF: `sorry` is here (Lean: " + m["message"] + ")") if is_sorry_site
                    else "Lean: " + m["message"]})
    if not out and report.get("status") not in ("passed", None) and first is not None:
        out.append({"file": str(source_root / first), "line": 1, "col": 1, "severity": "warning",
                    "message": "QED_LEAF: " + (worker_reason or f"verdict {report.get('status')}")})
    return out


def format_line(d: dict) -> str:
    return f"{d['file']}:{d['line']}:{d['col']}: {d['severity']}: {d['message']}"


def summary_line(summary: dict) -> str:
    report = summary.get("report_doc", {})
    checks: dict[str, set] = {}
    for row in report.get("checks", []):
        checks.setdefault(row["target"], set()).add(row["status"])
    passed = sum(1 for s in checks.values() if s == {"passed"})
    reason = report.get("reason") or (report.get("worker") or {}).get("reason")
    hint = ""
    if reason and "dependency digest mismatch" in reason:
        hint = "  (dependencies were rebuilt: run the task 'QED_LEAF: pin dependencies')"
    return (f"QED_LEAF {summary.get('status', '?').upper()}: {passed}/{len(checks)} theorems passed"
            + (f" — {reason}" if reason and summary.get("status") != "passed" else "")
            + f"  [report {str(summary.get('report', ''))[:12]}]{hint}")
