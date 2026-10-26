"""Invoke the authoritative Lean policy decision (``qedleaf-policy``).

The Lean package under ``policy/`` defines ``Policy.decide`` and proves what
``passed`` implies. Its executable reads the profile and the Evidence JSON
and prints ``{"outcome": ..., "reasons": [...]}``. Python never re-derives
the outcome: when the executable is unavailable the outcome is
``inconclusive`` with authority ``none``.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .hashing import digest_file
from .manifest import resolve_tool

EXECUTABLE = "qedleaf-policy"


def decide(profile_doc: dict | None, evidence_doc: dict, env: dict, run_dir: Path) -> dict:
    if profile_doc is None:
        return {"outcome": "inconclusive", "reasons": ["no profile"], "authority": "none", "binary_digest": ""}
    binary = resolve_tool(EXECUTABLE, env)
    if not binary:
        return {"outcome": "inconclusive", "reasons": [f"{EXECUTABLE} executable unavailable; the Lean policy is authoritative"],
                "authority": "none", "binary_digest": ""}
    profile_path = run_dir / "policy-profile.json"
    evidence_path = run_dir / "policy-evidence.json"
    profile_path.write_text(json.dumps(profile_doc, sort_keys=True), encoding="utf-8")
    evidence_path.write_text(json.dumps(evidence_doc, sort_keys=True), encoding="utf-8")
    try:
        minimal = {"PATH": "/usr/bin:/bin", "HOME": env.get("HOME", "/")}
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE"):   # Windows cannot start a process without these
            if env.get(key):
                minimal[key] = env[key]
        proc = subprocess.run([binary, str(profile_path), str(evidence_path)], capture_output=True, text=True, timeout=120,
                              env=minimal)
    except (OSError, subprocess.TimeoutExpired) as error:
        return {"outcome": "inconclusive", "reasons": [f"{EXECUTABLE} failed to run: {error}"], "authority": "none",
                "binary_digest": digest_file(Path(binary))}
    digest = digest_file(Path(binary))
    if proc.returncode not in (0, 1, 2):
        return {"outcome": "inconclusive", "reasons": [f"{EXECUTABLE} exited {proc.returncode}: {proc.stderr[:300]}"],
                "authority": "lean", "binary_digest": digest}
    try:
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        outcome = out["outcome"]
        reasons = [str(r) for r in out.get("reasons", [])]
    except (ValueError, KeyError, IndexError):
        return {"outcome": "inconclusive", "reasons": [f"{EXECUTABLE} produced no decision: {proc.stdout[:200]!r}"],
                "authority": "lean", "binary_digest": digest}
    if outcome not in ("passed", "failed", "inconclusive"):
        return {"outcome": "inconclusive", "reasons": [f"{EXECUTABLE} produced unknown outcome {outcome!r}"],
                "authority": "lean", "binary_digest": digest}
    expected_code = {"passed": 0, "failed": 1, "inconclusive": 2}[outcome]
    if proc.returncode != expected_code:
        return {"outcome": "inconclusive", "reasons": [f"{EXECUTABLE} exit code {proc.returncode} disagrees with outcome {outcome}"],
                "authority": "lean", "binary_digest": digest}
    return {"outcome": outcome, "reasons": reasons, "authority": "lean", "binary_path": binary, "binary_digest": digest}
