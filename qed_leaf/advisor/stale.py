"""STALE detection (M5).

A release result is STALE when any file in the target's import closure has
changed since the certificate was produced. This is a *display* state, never a
Gate outcome: it is computed by comparing current on-disk digests with the
certificate's recorded closure/subject digests.
"""
from __future__ import annotations

import json
from pathlib import Path

from ..gate.hashing import digest_file


def closure_digests_from_certificate(cert_path: Path) -> dict:
    data = json.loads(Path(cert_path).read_text(encoding="utf-8"))
    st = data.get("statement", {})
    ev = st.get("qedleaf", {}).get("evidence", {})
    return {
        "candidate_source_digest": ev.get("candidate", {}).get("source_digest"),
        "import_closure_digest": ev.get("candidate", {}).get("import_closure_digest"),
        "protected_digest": ev.get("protected", {}).get("digest"),
        "outcome": data.get("effective_outcome"),
        "import_closure": st.get("qedleaf", {}).get("evidence", {}).get(  # optional detailed map, if present
            "invocation", {}).get("import_closure", {}),
    }


def is_stale(cert_path: Path, candidate_dir: Path, protected_spec_dir: Path,
             candidate_modules: list[str], source_roots: list[str] | tuple = ()) -> dict:
    """Recompute the candidate source digest and compare with the certificate.

    Returns {stale: bool, changed: [...], reason}. A missing file or any digest
    difference is STALE. This deliberately does not re-run the Gate.
    """
    from ..gate import workspace
    from ..gate.hashing import digest_json
    recorded = closure_digests_from_certificate(cert_path)
    try:
        report = workspace.inspect_candidate(candidate_dir, candidate_modules,
                                             profile_toolchain="", limits={"max_files": 1000, "max_source_bytes": 8 << 20},
                                             source_roots=source_roots)
    except (ValueError, OSError) as error:
        return {"stale": True, "changed": [], "reason": f"candidate no longer inspectable: {error}"}
    current = digest_json({k: v for k, v in report.files.items()})
    changed = current != recorded["candidate_source_digest"]
    prot_digest, _ = workspace.digest_tree(protected_spec_dir, include=lambda r: not r.startswith(".lake/")) \
        if protected_spec_dir.exists() else (None, {})
    prot_changed = prot_digest != recorded["protected_digest"]
    stale = changed or prot_changed
    reasons = []
    if changed:
        reasons.append("candidate source changed since the certificate")
    if prot_changed:
        reasons.append("protected specification changed since the certificate")
    return {"stale": stale, "changed": reasons, "reason": "; ".join(reasons) or "up to date",
            "certificate_outcome": recorded["outcome"], "recorded_source": recorded["candidate_source_digest"],
            "current_source": current}
