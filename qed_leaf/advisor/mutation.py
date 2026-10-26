"""Mutation testing of candidate definitions (M7, Tier 4 #23). Advisory only.

Two layers:

* ``generate_mutants`` — the original textual operators, kept for
  ``qed-leaf mutate-preview`` (a cheap, offline hint of what could be mutated);
* ``run_semantic_mutation`` — the real thing: ``Mutate.lean`` mutates the
  *elaborated* value of each definition (re-synthesising instances with
  ``mkAppM``), propagates the mutant through every local definition the
  target depends on, and asks the kernel whether the target's original proof
  still type-checks. ``killed`` means the proof genuinely depends on the
  definition; ``survived`` means the target cannot tell the difference — a
  weak or vacuous specification, flagged ``reviewer-required``.

Neither layer can change a Gate verdict.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..model import digest
from ..worker import (DEFAULT_HEARTBEATS, DEFAULT_MEMORY_MB, TOOLCHAIN, adapter_digest, driver_file, prepare_workspace,
                      run_driver)

# operator families (binary-op replacement, boolean flip, off-by-one) applied
# textually to definition bodies; each yields at most a few mutants.
OPERATORS = [
    (r"\+", "-", "arith +→-"),
    (r"\*", "+", "arith *→+"),
    (r"<", "≤", "rel <→≤"),
    (r"≤", "<", "rel ≤→<"),
    (r"\btrue\b", "false", "bool true→false"),
    (r"\bNat\.succ\b", "id", "succ→id"),
]
MARKER = "QED_LEAF_MUTANTS"


@dataclass
class Mutant:
    operator: str
    location: str
    classification: str = "invalid"  # killed | survived | unrelated | invalid | timed-out
    detail: str = ""


@dataclass
class MutationReport:
    target_defs: list[str] = field(default_factory=list)
    mutants: list[Mutant] = field(default_factory=list)

    @property
    def score(self) -> float:
        scored = [m for m in self.mutants if m.classification in ("killed", "survived")]
        if not scored:
            return 0.0
        killed = sum(1 for m in scored if m.classification == "killed")
        return killed / len(scored)

    def to_json(self) -> dict:
        return {"target_defs": self.target_defs,
                "mutation_score": round(self.score, 3),
                "counts": {c: sum(1 for m in self.mutants if m.classification == c)
                           for c in ("killed", "survived", "unrelated", "invalid", "timed-out")},
                "survivors": [{"operator": m.operator, "location": m.location, "detail": m.detail}
                              for m in self.mutants if m.classification == "survived"],
                "severity": "reviewer-required" if any(m.classification == "survived" for m in self.mutants) else "info"}


def generate_mutants(source: str) -> list[tuple[str, str, str]]:
    """Return (mutated_source, operator_label, location) for each applicable operator (first hit only)."""
    out = []
    for pattern, repl, label in OPERATORS:
        m = re.search(pattern, source)
        if m:
            mutated = source[: m.start()] + repl + source[m.end():]
            out.append((mutated, label, f"offset {m.start()}"))
    return out


def driver_source(modules: list[str]) -> str:
    # Lean 4.19+ checks theorems asynchronously inside addDecl and reports kernel errors at the end of the
    # file; the driver needs the verdict synchronously and catchable, or "survived" would mean nothing.
    return driver_file("QEDLeafAdapterMutate", "qed_leaf_mutate", modules, prelude="set_option Elab.async false in\n")


def run_semantic_mutation(files: dict[str, str], target: str, definitions: list[str], *, max_positions: int = 2,
                          timeout: float = 600, memory_mb: int = DEFAULT_MEMORY_MB, toolchain: str = TOOLCHAIN,
                          dependencies: list[dict] | tuple = (), cache_dir: Path | None = None, jobs: int = 1,
                          run_root: Path | None = None) -> dict:
    """Mutate ``definitions`` at the term level and re-check ``target``'s proof against each mutant."""
    ws = prepare_workspace(files, timeout, memory_mb, DEFAULT_HEARTBEATS, toolchain, dependencies, cache_dir, jobs, run_root)
    base = {"logs": ws.logs, "cache": {k: v for k, v in ws.cache.items() if k != "dir"}}
    if ws.failure:
        return {**ws.failure, **base}
    key = digest({"driver": adapter_digest("QEDLeafAdapterMutate"), "modules": sorted(ws.module_keys.items()), "target": target,
                  "definitions": sorted(definitions), "max_positions": max_positions})
    result = run_driver(ws, "QEDLeafMutate", driver_source(sorted(ws.modules)), MARKER, timeout, memory_mb, DEFAULT_HEARTBEATS,
                        cache_key=key, adapter="QEDLeafAdapterMutate",
                        args={"modules": sorted(ws.modules), "target": target, "definitions": list(definitions),
                              "max_positions": int(max_positions)})
    base["cache"] = {k: v for k, v in ws.cache.items() if k != "dir"}
    if result["status"] != "passed":
        return {**result, **base}
    report = MutationReport(target_defs=list(definitions))
    for row in result["value"]:
        report.mutants.append(Mutant(operator=row.get("operator", "?"), location=f"{row.get('definition')}@{row.get('position')}",
                                     classification=row.get("classification", "invalid"), detail=row.get("detail", "")))
    return {"status": "passed", "target": target, "report": report.to_json(), "mutants": result["value"],
            "cached": result.get("cached", False), **base}
