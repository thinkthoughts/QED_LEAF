"""StandaloneBackend: in-house statement checks + leanchecker + con-leche + external kernels.

This is the path for toolchains without Lake's own `--paranoid` (Lean 4.33.1).
The statement, definition-hole and protected-spec checks are computed from the
two exports the Gate produced itself (no external judge); every process that
touches candidate code runs under the profile's sandbox.

The replay, con-leche and every kernel row are independent processes over the same build and export; on a
large development each takes hours. They run in three phases, each through `GateRun.run_concurrently` (side by side
when QEDLEAF_CHECKER_JOBS > 1): the required rows first, then the advisory rows, then the `solo` rows one at a time.
An advisory kernel is the OOM killer's first choice (runner: oom_score_adj), and beside the replay's memory peak on
the RH development it was killed before it could judge anything (job 16762: lean4lean, nanoda and con-ron, all -9);
after the required rows the peak is over, and the advisory kernels get the node. Disagreements are judged only once
all phases have finished: a kernel's rejection counts against the replay's acceptance whichever finished first.
"""
from __future__ import annotations

import functools


class StandaloneBackend:
    name = "standalone"

    def available(self, gate) -> tuple[bool, str]:
        if not gate.manifest or not gate.manifest.path(gate.profile.doc["exporter"]["executable"]):
            return False, "exporter unavailable"
        return True, "standalone"

    def run_checkers(self, gate) -> None:
        prof = gate.profile
        candidate_modules = prof.doc["candidate"]["modules"]
        gate._run_statement_checks()
        kernels = gate.kernel_rows()
        # phase 1: the required rows (the verdict's). The replay is required wherever leanchecker is in the profile.
        required = [("leanchecker", functools.partial(gate._run_leanchecker, candidate_modules))]
        advisory = []
        con_leche = prof.checker("con-leche")
        if con_leche is not None:
            task = ("con-leche", functools.partial(gate._run_con_leche, gate._candidate_export_file,
                                                   gate.evidence.export_digests.get(candidate_modules[0], "")))
            (required if con_leche.get("required") else advisory).append(task)
        for chk in kernels:
            if not chk.get("solo"):
                (required if chk.get("required") else advisory).append(
                    (chk["name"], functools.partial(gate._run_external_kernel, chk)))
        # a `solo` row needs the node to itself (a whole-closure replay such as `leanchecker-paranoid --fresh`): it runs
        # once every other checker has finished, one at a time, in profile order
        solo = [chk for chk in kernels if chk.get("solo")]
        gate.evidence.invocation["checker_phases"] = {"required": [n for n, _ in required],
                                                      "advisory": [n for n, _ in advisory],
                                                      "solo": [chk["name"] for chk in solo]}
        gate.evidence.invocation["solo_checkers"] = [chk["name"] for chk in solo]
        results = list(gate.run_concurrently([task for _, task in required]))
        results += list(gate.run_concurrently([task for _, task in advisory]))
        results += [gate._run_external_kernel(chk) for chk in solo]
        for result in results:
            if isinstance(result, tuple):                     # a kernel row: (checker, state, diagnostic)
                gate._note_kernel_disagreement(*result)
        if prof.checker("vacuity-probe") is not None:
            gate._run_vacuity_probe()
