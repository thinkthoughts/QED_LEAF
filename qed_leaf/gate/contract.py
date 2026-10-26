"""The backend result contract and the Evidence structure.

One record per (checker, target) invocation, whatever the backend. The state
vocabulary is closed; anything a backend cannot map onto it is ``crash`` or
``not-run`` and therefore never contributes to ``passed``.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

STATES = ("accepted", "rejected", "unsupported", "timeout", "oom", "crash", "not-run")
OUTCOMES = ("passed", "failed", "inconclusive")

# Precedence rule: only these checkers' rejections are authoritative enough to
# yield `failed`. Any other required checker (an external kernel, an advisory
# checker) rejecting a candidate the kernel accepted is recorded as a
# *disagreement* and yields `inconclusive` with reviewer escalation. Never
# `passed` either way. Mirrors `QEDLeaf.authoritative` in the Lean policy.
AUTHORITATIVE_CHECKERS = frozenset({"lean-build", "leanchecker", "statement-match", "definition-hole", "protected-audit",
                                    "vacuity-probe", "ledger-audit", "target-exists", "obligations"})
# checkers the Gate computes itself from its own artifacts (no binary)
INTERNAL_CHECKERS = frozenset({"lean-build", "statement-match", "definition-hole", "protected-audit", "vacuity-probe",
                               "ledger-audit", "target-exists", "obligations"})


@dataclass
class BackendResult:
    checker: str
    target: str
    state: str
    command: list[str] = field(default_factory=list)
    stdout: str = ""
    stderr: str = ""
    exit_code: int | None = None
    duration_seconds: float = 0.0
    binary_path: str = ""
    binary_digest: str = ""
    profile_id: str = ""
    profile_digest: str = ""
    input_digest: str = ""
    resources: dict = field(default_factory=dict)
    diagnostic: str = ""
    # Free-form, checker-specific facts the policy may consult (e.g. the
    # canonical hashes a statement match compared). Never used to *derive* the state.
    facts: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.state not in STATES:
            raise ValueError(f"unknown backend state {self.state!r}")

    def to_json(self) -> dict:
        return asdict(self)


def truncate(text: str, limit: int = 64 * 1024) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...[truncated {len(text) - limit} bytes]"
