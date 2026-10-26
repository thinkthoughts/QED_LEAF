"""QEDSoft formal-tool adapter.

QEDSoft (verifier-guided autoformalization for RTL) generates Lean 4 proof
contracts and requires an external formal-tool adapter to return proof
evidence; its own vocabulary is fail-closed:

* ``PROVED``     — the only accepted status;
* ``UNVERIFIED`` — a requested external check did not run;
* ``BLOCKED``    — conversion, coverage, alignment or pins are incomplete.

QED_LEAF maps onto it exactly: ``passed`` → ``PROVED``; ``failed`` → ``BLOCKED``;
``inconclusive`` → ``UNVERIFIED``, except when the analyzer could not even
start for a *configuration* reason (toolchain pin, dependency digest, missing
protected specification, snapshot limits) — those are ``BLOCKED`` because no
amount of re-running will change them.

The adapter attaches the evidence QEDSoft's proof manifest needs: the report
id (content address), the per-target axiom closures, and every pattern-scoped
axiom the profile permitted with the trust it declared — which is how a
``bv_decide`` proof that reached the SAT solver is distinguished from one that
normalisation closed (see ``permitted_axiom_patterns``).
"""
from __future__ import annotations

import json
from pathlib import Path

STATUS = {"passed": "PROVED", "failed": "BLOCKED", "inconclusive": "UNVERIFIED"}
BLOCKING_REASONS = ("toolchain", "dependency digest", "dependency ", "pin", "protected specification",
                    "exceeds limits", "build artifacts", "acknowledgement")


def adapt(report: dict) -> dict:
    formal = report.get("formal_verification", report.get("status", "inconclusive"))
    status = STATUS.get(formal, "UNVERIFIED")
    reason = report.get("reason") or (report.get("worker") or {}).get("reason") or ""
    if status == "UNVERIFIED" and any(key in str(reason) for key in BLOCKING_REASONS):
        status = "BLOCKED"
    failed = sorted({c["check"] for c in report.get("checks", []) if c["status"] == "failed"})
    axioms = {c["target"]: c["evidence"].get("axioms", []) for c in report.get("checks", [])
              if c["check"] == "axiom-policy" and isinstance(c.get("evidence"), dict)}
    return {
        "status": status,
        "qedleaf_outcome": formal,
        "reason": reason or (", ".join(failed) if failed else None),
        "failed_checks": failed,
        "targets": report.get("policy", {}).get("targets", []),
        "toolchain": report.get("toolchain"),
        "evidence": {
            "report_id": report.get("_id"),
            "axiom_closures": axioms,
            "declared_trust": report.get("declared_trust", []),
            "mathematical_fidelity": report.get("mathematical_fidelity", "review-pending"),
        },
        "note": "PROVED is a formal-verification verdict only; mathematical fidelity remains a reviewer decision",
    }


def adapt_file(path: Path) -> dict:
    doc = json.loads(Path(path).read_text(encoding="utf-8"))
    doc["_id"] = Path(path).stem
    return adapt(doc)
