"""Vacuity and faithfulness probes (M7), advisory only.

Grounded in the June-2026 results that compilation is not faithfulness: a
statement can type-check yet be vacuous (dropped or contradictory hypotheses).
These probes are *evidence for a reviewer*, never a Gate verdict.

Two mechanical probes run real Lean tactics in the sandbox:

1. hypothesis-consistency: try to derive `False` from a target's hypotheses
   with bounded automation. Success is a strong vacuity signal (the theorem is
   about an impossible situation).
2. hypothesis-ablation: drop each hypothesis and try to re-prove the goal with
   bounded automation; the fraction of hypotheses that are load-bearing is the
   vacuity score (1.0 = every hypothesis matters; low = suspicious).

An optional LLM faithfulness judgment can be attached by a caller, but is
labelled "model-opinion" and is never mechanical evidence.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class VacuityReport:
    target: str
    hypotheses: int = 0
    load_bearing: int = 0
    contradictory_hypotheses: bool = False
    vacuity_score: float = 1.0
    notes: list[str] = field(default_factory=list)
    probes: list[dict] = field(default_factory=list)

    def to_json(self) -> dict:
        return {"target": self.target, "hypotheses": self.hypotheses, "load_bearing": self.load_bearing,
                "contradictory_hypotheses": self.contradictory_hypotheses, "vacuity_score": round(self.vacuity_score, 3),
                "severity": "reviewer-required" if (self.contradictory_hypotheses or self.vacuity_score < 0.5) else "info",
                "notes": self.notes, "probes": self.probes}


CONSISTENCY_PROBE = """import {module}
open Classical in
example : True := by
  -- placeholder; real probes are generated per-target by build_probes
  trivial
"""


def build_probe_source(module: str, statement: str, mode: str, tactic: str = "omega <;> simp_all <;> decide") -> str:
    """Generate a Lean file that probes one statement.

    mode = "consistency": assert `False` under the hypotheses (a proof means vacuous).
    mode = "ablation": re-prove the conclusion after dropping a hypothesis.
    The caller fills `statement` with a fully applied Prop and its hypotheses.
    """
    if mode == "consistency":
        return (f"import {module}\n\n"
                f"-- vacuity probe: can the hypotheses of the target prove False?\n"
                f"example {statement} : False := by\n  first | (omega) | (simp_all) | (exact absurd rfl (by decide)) | sorry\n")
    return (f"import {module}\n\nexample {statement} := by\n  first | (omega) | (simp_all) | (aesop) | sorry\n")
