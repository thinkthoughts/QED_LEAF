"""Deterministic advisory lints (M6).

Each finding is one of three severities and is *advisory* — never a blocker in
itself. The Gate decides release; these help a human fix a candidate before
submitting it. Findings are computed from the same export the Gate produces,
so they never disagree with it, and from the profile.

Findings implemented here work from the export/ledger alone (no editor):
- forbidden-axiom: a target's logical ledger contains an axiom outside the
  profile's permitted list (blocker-for-this-profile).
- forbidden-execution-boundary: likewise for the execution ledger.
- missing-witness: a `nonvacuous` target whose witness theorem is absent.
- missing-complexity / missing-refinement: obligation theorem absent.

Editor-only lints (unused binder, proof holes) are produced by the Lean-side
linter adapter in `advisor/InfoView.lean` (M6 skeleton); they carry code
actions but, like everything here, cannot make a proof release-approved.
"""
from __future__ import annotations

from dataclasses import dataclass, field

BLOCKER = "blocker"          # would make the Gate fail under this profile
WARNING = "warning"          # worth fixing; not necessarily a failure
REVIEW = "reviewer-required"  # a human must decide


@dataclass
class Finding:
    rule: str
    severity: str
    target: str
    message: str
    code_action: str | None = None
    detail: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {"rule": self.rule, "severity": self.severity, "target": self.target, "message": self.message,
                "code_action": self.code_action, "detail": self.detail}


def lint_from_export(profile_doc: dict, export) -> list[Finding]:
    findings: list[Finding] = []
    permitted_ax = set(profile_doc["permitted_axioms"])
    permitted_ex = set(profile_doc["permitted_execution_boundaries"])
    target_names = {t["name"] for t in profile_doc["targets"]}
    for t in profile_doc["targets"]:
        name = t["name"]
        if not export.well_formed or name not in export.decls:
            continue
        bad_ax = sorted(set(export.logical_ledger(name)) - permitted_ax)
        for ax in bad_ax:
            action = ("Remove the dependency on this axiom, or (if intended) add it to the profile's "
                      "permitted_axioms in a new profile version reviewed by a human.")
            if ax == "sorryAx":
                action = "This proof (or a lemma it uses) contains `sorry`. Complete the proof."
            findings.append(Finding("forbidden-axiom", BLOCKER, name,
                                    f"target {name} transitively uses axiom `{ax}`, not in permitted_axioms",
                                    code_action=action, detail={"axiom": ax}))
        bad_ex = sorted(set(export.execution_ledger(name)) - permitted_ex)
        for ex in bad_ex:
            findings.append(Finding("forbidden-execution-boundary", BLOCKER, name,
                                    f"target {name} crosses execution boundary `{ex}`, not permitted by this profile",
                                    code_action="Remove the unsafe/partial dependency, isolate it as a reviewed trusted "
                                                "boundary in permitted_execution_boundaries, or choose a lower-assurance profile.",
                                    detail={"boundary": ex}))
        for ob in t.get("obligations", []):
            ref = {"nonvacuous": t.get("witness"), "complexity": t.get("bound_theorem"),
                   "refinement": t.get("relation_theorem")}.get(ob)
            if ref and ref not in export.decls:
                findings.append(Finding(f"missing-{ob}", BLOCKER, name,
                                        f"target {name} has obligation `{ob}` but its theorem `{ref}` is not present",
                                        code_action=f"Add and prove `{ref}` (the {ob} obligation template).",
                                        detail={"obligation": ob, "expected": ref}))
    return findings


def lint_from_facts(facts: list[dict], targets: list[str], modules: list[str]) -> list[Finding]:
    """Import-closure hygiene from the Lean adapter's facts: any declaration of the listed modules that
    carries ``sorry`` is a hazard for every target that might come to depend on it (Tier 2 #16, a common
    benchmark layout: a solution module importing a ``sorry``-ed statement module)."""
    findings: list[Finding] = []
    for f in facts:
        name = f.get("name", "")
        if name in targets or f.get("module") not in modules:
            continue
        if "sorryAx" in f.get("axioms", []):
            findings.append(Finding("import-closure-sorry", WARNING, name,
                                    f"declaration {name} (module {f.get('module')}) carries sorry; a sorry-ed declaration acts as an axiom "
                                    "for anything that uses it",
                                    code_action="Prove it, or isolate it in a module the candidate does not import.",
                                    detail={"module": f.get("module"), "axioms": f.get("axioms", [])}))
    return findings
