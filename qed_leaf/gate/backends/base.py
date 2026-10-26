"""Backend strategy interface.

A backend decides *how* the configured checkers are run against the
Gate-produced artifacts. Both backends emit the same Evidence schema; the
difference is only the mechanism. `select` chooses one from the profile's
probed Lake capabilities and an optional override.
"""
from __future__ import annotations

from typing import Protocol


class Backend(Protocol):
    name: str

    def available(self, gate) -> tuple[bool, str]:
        """Whether this backend can run under the current profile/manifest."""
        ...

    def run_checkers(self, gate) -> None:
        """Run every configured checker, recording results on gate.evidence."""
        ...


def select(gate, override: str | None) -> "Backend":
    from .lake_paranoid import LakeParanoidBackend
    from .standalone import StandaloneBackend
    caps = gate.manifest.capabilities if gate.manifest else {}
    if override == "standalone":
        return StandaloneBackend()
    if override == "lake-paranoid":
        return LakeParanoidBackend()
    # auto: prefer the toolchain's own paranoid path when it exists, else standalone
    if caps.get("lake_paranoid"):
        return LakeParanoidBackend()
    return StandaloneBackend()
