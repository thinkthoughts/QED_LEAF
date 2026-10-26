"""The Evidence document: everything the policy decision is a function of.

The same JSON is consumed by the Lean policy package (authoritative) and by
the Python pre-check (early exit only). Keep this schema and
``policy/QEDLeafPolicy/Json.lean`` in lock-step; ``tests/test_gate_m2.py``
round-trips documents through both. Fields the Lean parser does not know
(``declared_trust``, ``dependencies``, ``isolation``) are ignored by it and
recorded for the certificate.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .contract import STATES, BackendResult
from .hashing import digest_json

SCHEMA = "qedleaf-evidence/1"


@dataclass
class Evidence:
    profile_id: str
    profile_digest: str
    toolchain_matches: bool = False
    sandbox_ok: bool = False
    protected_digest_matches: bool = False
    candidate_pins_match: bool = False
    export_well_formed: bool = False
    export_format_version: str = ""
    candidate_source_digest: str = ""
    import_closure_digest: str = ""
    protected_digest: str = ""
    olean_digests: dict[str, str] = field(default_factory=dict)
    export_digests: dict[str, str] = field(default_factory=dict)
    targets_present: list[str] = field(default_factory=list)
    matrix: list[dict] = field(default_factory=list)          # {checker, target, state}
    ledgers: dict[str, dict] = field(default_factory=dict)    # target -> {logical: [...], execution: [...]}
    obligations: list[dict] = field(default_factory=list)     # {target, obligation, satisfied, detail}
    disagreement: bool = False
    disagreements: list[dict] = field(default_factory=list)
    declared_trust: list[dict] = field(default_factory=list)  # {target, axiom, pattern, trust}
    dependencies: list[dict] = field(default_factory=list)    # {name, rev, olean_digest}
    isolation: str = "none"                                    # landlock | windows-job | none
    results: list[dict] = field(default_factory=list)         # full BackendResult records
    environment_problems: list[str] = field(default_factory=list)
    resources: dict = field(default_factory=dict)
    invocation: dict = field(default_factory=dict)

    def record(self, result: BackendResult) -> None:
        self.results.append(result.to_json())
        if result.checker not in ("exporter",):
            self.set_cell(result.checker, result.target, result.state)

    def set_cell(self, checker: str, target: str, state: str) -> None:
        if state not in STATES:
            raise ValueError(state)
        for cell in self.matrix:
            if cell["checker"] == checker and cell["target"] == target:
                cell["state"] = state
                return
        self.matrix.append({"checker": checker, "target": target, "state": state})

    def cell(self, checker: str, target: str) -> str:
        for c in self.matrix:
            if c["checker"] == checker and c["target"] == target:
                return c["state"]
        return "not-run"

    def to_json(self) -> dict:
        doc = {
            "schema": SCHEMA,
            "profile": {"id": self.profile_id, "digest": self.profile_digest},
            "toolchain_matches": self.toolchain_matches,
            "sandbox_ok": self.sandbox_ok,
            "protected_digest_matches": self.protected_digest_matches,
            "candidate_pins_match": self.candidate_pins_match,
            "export_well_formed": self.export_well_formed,
            "export_format_version": self.export_format_version,
            "candidate": {"source_digest": self.candidate_source_digest,
                          "import_closure_digest": self.import_closure_digest},
            "protected": {"digest": self.protected_digest},
            "artifacts": {"olean_digests": dict(sorted(self.olean_digests.items())),
                          "export_digests": dict(sorted(self.export_digests.items()))},
            "targets_present": sorted(self.targets_present),
            "matrix": sorted(self.matrix, key=lambda c: (c["checker"], c["target"])),
            "ledgers": {t: {"logical": sorted(v.get("logical", [])), "execution": sorted(v.get("execution", []))}
                        for t, v in sorted(self.ledgers.items())},
            "obligations": sorted(self.obligations, key=lambda o: (o["target"], o["obligation"])),
            "disagreement": self.disagreement,
            "disagreements": self.disagreements,
            "declared_trust": sorted(self.declared_trust, key=lambda d: (d["target"], d["axiom"])),
            "dependencies": sorted(self.dependencies, key=lambda d: d.get("name", "")),
            "isolation": self.isolation,
            "environment_problems": list(self.environment_problems),
            "results": self.results,
            "resources": self.resources,
            "invocation": self.invocation,
        }
        return doc

    def policy_view(self) -> dict:
        """The subset the decision is a function of (no logs, no timing)."""
        doc = self.to_json()
        for volatile in ("results", "resources", "invocation", "disagreements", "environment_problems"):
            doc.pop(volatile, None)
        return doc

    def policy_digest(self) -> str:
        return digest_json(self.policy_view())
