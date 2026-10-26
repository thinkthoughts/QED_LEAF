"""Mechanical vacuity probe (analyzer-level; the Advisor reuses it).

``Vacuity.lean`` runs *inside the candidate's own workspace* and, for every
target, telescopes the statement's binders and asks bounded automation two
questions with real Lean tactics:

1. can ``False`` be derived from the hypotheses alone? A success is a
   kernel-checked proof that the theorem is about an impossible situation —
   authoritative evidence of vacuity, which is why ``vacuity-probe`` may be a
   *required* checker;
2. with the goal itself, which hypotheses are load-bearing? Each Prop
   hypothesis the goal does not depend on is cleared in turn and the goal
   re-attempted; a hypothesis whose removal changes nothing is reported.
   This part is only informative when automation proves the goal *with*
   every hypothesis (``baseline_provable``); otherwise the score is ``null``,
   never a silent 1.0.
"""
from __future__ import annotations

import json
from pathlib import Path

from .model import digest
from .worker import (DEFAULT_HEARTBEATS, DEFAULT_MEMORY_MB, TOOLCHAIN, adapter_digest, driver_file, prepare_workspace,
                     run_driver)

MARKER = "QED_LEAF_VACUITY"


def driver_source(modules: list[str]) -> str:
    return driver_file("QEDLeafAdapterVacuity", "qed_leaf_vacuity", modules)


def vacuity_probe(files: dict[str, str], targets: list[str], *, timeout: float = 300, memory_mb: int = DEFAULT_MEMORY_MB,
                  toolchain: str = TOOLCHAIN, dependencies: list[dict] | tuple = (), cache_dir: Path | None = None,
                  jobs: int = 1, run_root: Path | None = None) -> dict:
    ws = prepare_workspace(files, timeout, memory_mb, DEFAULT_HEARTBEATS, toolchain, dependencies, cache_dir, jobs, run_root)
    base = {"logs": ws.logs, "cache": {k: v for k, v in ws.cache.items() if k != "dir"}, "waves": ws.waves}
    if ws.failure:
        return {**ws.failure, **base}
    key = digest({"driver": adapter_digest("QEDLeafAdapterVacuity"), "modules": sorted(ws.module_keys.items()),
                  "targets": sorted(targets)})
    result = run_driver(ws, "QEDLeafVacuity", driver_source(sorted(ws.modules)), MARKER, timeout, memory_mb,
                        DEFAULT_HEARTBEATS, cache_key=key, adapter="QEDLeafAdapterVacuity", args={"targets": sorted(targets)})
    base["cache"] = {k: v for k, v in ws.cache.items() if k != "dir"}
    if result["status"] != "passed":
        return {**result, **base}
    rows = result["value"]
    if not isinstance(rows, list) or any(not isinstance(r, dict) or "name" not in r for r in rows):
        return {"status": "inconclusive", "reason": "vacuity driver produced an unexpected document", **base}
    results = {}
    for r in rows:
        hyps = int(r.get("prop_hypotheses", 0))
        lb = int(r.get("load_bearing", 0))
        baseline = bool(r.get("baseline_provable", False))
        score = None if (hyps and not baseline) else (1.0 if hyps == 0 else round(lb / hyps, 3))
        results[r["name"]] = {**r, "vacuity_score": score,
                              "severity": "reviewer-required" if (r.get("contradictory") or (score is not None and score < 0.5)) else "info"}
    return {"status": "passed", "results": results, "cached": result.get("cached", False), **base}
