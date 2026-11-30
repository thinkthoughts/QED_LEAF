"""Backend strategy interface.

A backend decides *how* the configured checkers are run against the
Gate-produced artifacts. Both backends emit the same Evidence schema; the
difference is only the mechanism. `select` chooses one from the profile's
checkers, the probed Lake capabilities and an optional override.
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
    # auto: the paranoid path when the profile asks for it (a `lake-paranoid` checker row) and the pinned Lake has
    # the flag. A profile that asks for it on a Lake without the flag keeps the standalone path and the row stays
    # `not-run`, which blocks `passed` when the row is required: never a silent downgrade, never a silent upgrade.
    if gate.profile is not None and gate.profile.checker("lake-paranoid") is not None and caps.get("lake_paranoid"):
        return LakeParanoidBackend()
    return StandaloneBackend()
