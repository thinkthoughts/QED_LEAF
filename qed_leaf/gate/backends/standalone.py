"""StandaloneBackend: in-house statement checks + leanchecker + con-leche + external kernels.

This is the path for toolchains without Lake's own `--paranoid` (Lean 4.33.1).
The statement, definition-hole and protected-spec checks are computed from the
two exports the Gate produced itself (no external judge); every process that
touches candidate code runs under the profile's sandbox.
"""
from __future__ import annotations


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
        gate._run_leanchecker(candidate_modules)
        if prof.checker("con-leche") is not None:
            gate._run_con_leche(gate._candidate_export_file, gate.evidence.export_digests.get(candidate_modules[0], ""))
        gate._run_external_kernels()
        if prof.checker("vacuity-probe") is not None:
            gate._run_vacuity_probe()
