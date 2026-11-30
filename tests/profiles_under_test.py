"""Which pinned profiles the Lean-dependent tests run against.

The Gate's profiles come in toolchain families: ``lean-4.33.1-*`` (the historical track), ``lean-4.35.0-*``
(the current one, whose toolchain bundles the external checkers) and ``lean-4.37.0-rc1-*`` (the same bundled set,
at the release the Riemann Hypothesis development pins). ``QEDLEAF_PROFILE_TOOLCHAIN`` selects the
family (default ``4.33.1``); the CI gate job sets it per matrix entry after pinning that family's drafts.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PROTECTED = REPO / "protected"
TOOLCHAIN_TAG = os.environ.get("QEDLEAF_PROFILE_TOOLCHAIN", "4.33.1")
TOOLCHAIN_NAME = f"leanprover/lean4:v{TOOLCHAIN_TAG}"


def profile_id(kind: str) -> str:
    return f"lean-{TOOLCHAIN_TAG}-{kind}"


def profile_path(kind: str, protected: Path = PROTECTED) -> Path:
    """The pinned document of ``lean-<tag>-<kind>``: the one the protected index records, else the highest version
    on disk (so the pure-Python tests can run before anything is re-pinned)."""
    pid = profile_id(kind)
    try:
        index = json.loads((protected / "index.json").read_text(encoding="utf-8"))
        entry = index.get("profiles", {}).get(pid)
        if entry and (protected / entry["path"]).is_file():
            return protected / entry["path"]
    except (OSError, ValueError):
        pass
    candidates = sorted((protected / "profiles").glob(f"{pid}.v*.json"),
                        key=lambda p: int(p.name[len(pid) + 2:-5]) if p.name[len(pid) + 2:-5].isdigit() else -1)
    return candidates[-1] if candidates else protected / "profiles" / f"{pid}.v1.json"


def toolchain_bin() -> Path | None:
    """The ``bin`` directory of the ``lean`` on PATH. ``shutil.which`` finds elan's proxy, whose directory holds no
    bundled checker, so the real root comes from ``lean --print-prefix``."""
    import shutil
    import subprocess
    lean = shutil.which("lean")
    if not lean:
        return None
    try:
        out = subprocess.run([lean, "--print-prefix"], capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        out = ""
    return Path(out, "bin") if out else Path(lean).parent


def bundled(name: str) -> bool:
    """``name`` is shipped in the toolchain's own ``bin`` (Lean 4.35: leanexport, con-leche, con-ron, nanoda_bin, ...)."""
    root = toolchain_bin()
    return bool(root) and ((root / name).exists() or (root / f"{name}.exe").exists())


def exporter_ready(tools_dir: str) -> bool:
    """The Gate's exporter: ``lean4export`` provisioned in the tools dir (4.33.1), or ``leanexport`` bundled with the
    pinned toolchain (4.35.0)."""
    if tools_dir and (Path(tools_dir) / "lean4export").exists():
        return True
    return bundled("leanexport")
