"""LakeParanoidBackend: everything the standalone backend runs, plus the toolchain's own
`lake comparator --paranoid` as the `lake-paranoid` checker row.

Lean 4.35's Lake judges a solution against a challenge: every named theorem
must state what the challenge states (compared on exported terms), use no
axiom outside the permitted list and be accepted by the kernel; with
`--paranoid` every checker bundled with the release (leanchecker-paranoid,
lean4lean, nanoda, con-leche, con-ron) must accept as well. The Gate runs it
inside its own sandbox, so Lake's bubblewrap sandbox is switched off
(`--inadvisably-no-sandbox`): a Landlock-restricted process cannot mount, and
QED_LEAF's launcher already denies the network and confines writes to
`.lake`. The row is one checker among the profile's and is not authoritative:
a rejection of a candidate the Lean kernel and the in-house checks accepted is
a recorded disagreement (inconclusive), never a pass, and exit 2 (a setup
problem, no verdict) is a crash. On a toolchain without the flag the row is
`not-run`, which blocks `passed` when the profile requires it: never a silent
downgrade to standalone.
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import outcome as outcome_mod
from ..runner import run
from .standalone import StandaloneBackend

CHECKER = "lake-paranoid"
DEFAULT_ARGS = ["--paranoid", "--inadvisably-no-sandbox"]


class LakeParanoidBackend:
    name = "lake-paranoid"

    def available(self, gate) -> tuple[bool, str]:
        caps = gate.manifest.capabilities if gate.manifest else {}
        if not caps.get("lake_paranoid"):
            return False, (f"the pinned Lake ({caps.get('probed_with', 'unknown')}) has no `lake comparator --paranoid`; "
                           "this toolchain cannot use the paranoid path")
        return True, "lake-paranoid"

    def run_checkers(self, gate) -> None:
        StandaloneBackend().run_checkers(gate)
        self.run_paranoid(gate)

    def run_paranoid(self, gate) -> None:
        prof = gate.profile
        chk = prof.checker(CHECKER)
        table = chk["exit_codes"] if chk else None
        ok, why = self.available(gate)
        if not ok:
            gate._inconclusive(f"lake-paranoid unavailable: {why}")
            gate._all_targets(CHECKER, "not-run", None, diagnostic=why)
            if gate.backend_override == "lake-paranoid":
                # the run demanded a capability the pinned toolchain lacks: a toolchain fact, recorded like a
                # capability drift, so the Lean policy (which reads the flag, not the reasons) cannot say passed
                gate.evidence.toolchain_matches = False
            return
        lake = str(Path(gate.toolchain_bin, "lake"))
        # the configuration a challenge author would ship: the protected module is the challenge, the candidate the
        # solution, every theorem target a judged theorem, every definition target a declared hole
        cfg = {"challenge_module": prof.doc["protected"]["modules"][0],
               "solution_module": prof.doc["candidate"]["modules"][0],
               "theorem_names": [t["name"] for t in prof.targets if t["kind"] == "theorem"],
               "definition_names": [t["name"] for t in prof.targets if t["kind"] == "definition"],
               "permitted_axioms": list(prof.doc["permitted_axioms"])}
        # written into the workspace, the one tree the sandboxed child may read
        cfg_path = gate.work / "qedleaf-comparator.json"
        cfg_path.write_text(json.dumps(cfg, indent=1), encoding="utf-8")
        args = list(chk.get("args", DEFAULT_ARGS)) if chk else list(DEFAULT_ARGS)
        rec = run([lake, "comparator", *args, "--config", cfg_path.name], gate.work, gate.limits, gate._spec())
        gate._log("lake-comparator-paranoid", rec)
        state = outcome_mod.map_exit(CHECKER, rec.exit_code, rec.reason, table)
        lines = [ln for ln in (rec.stdout + "\n" + rec.stderr).splitlines() if ln.strip()]
        diag = lines[-1][:300] if lines else ""
        gate._all_targets(CHECKER, state, rec, lake, diagnostic=diag,
                          input_digest=gate.evidence.export_digests.get(prof.doc["candidate"]["modules"][0], ""))
        gate._note_kernel_disagreement(CHECKER, state, diag)
