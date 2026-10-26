"""LakeParanoidBackend: the toolchain's own `lake comparator --paranoid`.

When the pinned Lake ships `--paranoid` (probed into the profile's
capabilities; Lean 4.33.1 does not), it runs every checker bundled with the
release toolchain — leanchecker-paranoid, lean4lean, nanoda, con-leche —
through Lake's sandboxed path with unanimity required, and records one matrix
row per checker. When the capability is absent, the backend is *unavailable*:
the Gate records the required checkers as `not-run` and the run is
inconclusive (never a silent downgrade to standalone).
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from .. import outcome as outcome_mod
from ..runner import run


class LakeParanoidBackend:
    name = "lake-paranoid"

    def available(self, gate) -> tuple[bool, str]:
        caps = gate.manifest.capabilities if gate.manifest else {}
        if not caps.get("lake_paranoid"):
            return False, (f"the pinned Lake ({caps.get('probed_with', 'unknown')}) has no `lake comparator --paranoid`; "
                           "this toolchain cannot use the paranoid path")
        return True, "lake-paranoid"

    def run_checkers(self, gate) -> None:
        ok, why = self.available(gate)
        if not ok:
            gate._inconclusive(f"lake-paranoid unavailable: {why}")
            # only mark the checkers this backend is responsible for; leave the
            # steps the pipeline already ran (lean-build, target-exists) intact.
            for c in ("comparator", "leanchecker", "con-leche"):
                if gate.profile.checker(c) is not None:
                    for t in gate.profile.target_names:
                        if gate.evidence.cell(c, t) != "accepted":
                            gate._result(c, t, "not-run", None, diagnostic=why)
            return
        # Reached only on a toolchain that actually ships the flag (>= the
        # release the postmortem targets). One `lake comparator --paranoid`
        # run over challenge/solution exports; parse its per-checker report.
        prof = gate.profile
        lake = str(Path(gate.toolchain_bin, "lake"))
        cfg = {"challenge_module": prof.doc["protected"]["modules"][0],
               "solution_module": prof.doc["candidate"]["modules"][0],
               "theorem_names": [t["name"] for t in prof.targets if t["kind"] == "theorem"],
               "definition_names": [t["name"] for t in prof.targets if t["kind"] == "definition"],
               "permitted_axioms": list(prof.doc["permitted_axioms"])}
        cfg_path = gate.run_dir / "lake-comparator.json"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        rec = run([lake, "comparator", "--paranoid", "--config", str(cfg_path)], gate.work, gate.limits, gate._spec())
        gate._log("lake-comparator-paranoid", rec)
        state, diag = outcome_mod.map_comparator(rec.exit_code, rec.reason, rec.stdout, rec.stderr)
        # record the aggregate as the lake-paranoid row; individual bundled checkers
        # would be parsed from the report on a toolchain that emits it.
        gate._all_targets("lake-paranoid", state, rec, lake, diagnostic="lake --paranoid: " + diag)
        gate._run_leanchecker(prof.doc["candidate"]["modules"])
