"""``qed-leaf batch``: N candidate directories × one policy (× one protected specification).

Each immediate subdirectory of ``--candidates`` is one candidate. All runs
share the analyzer's content-addressed cache, so the protected specification
is compiled once and every candidate's toolchain probe is a cache hit. The
aggregate is content-addressed like every other report; the exit status is
fail-closed (nonzero unless every candidate passed).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .analyze import run_analysis
from .store import Store


def run_batch(candidates: Path, policy_path: Path, output: Path, protected: Path | None = None,
              parallel: int = 1, **kw) -> dict:
    candidates = Path(candidates).resolve()
    dirs = sorted(p for p in candidates.iterdir() if p.is_dir() and not p.name.startswith("."))
    if not dirs:
        raise ValueError(f"no candidate directories under {candidates}")

    def one(path: Path) -> dict:
        try:
            s = run_analysis(path, policy_path, output, protected, local_trust=True, **kw)
            doc = s["report_doc"]
            return {"candidate": path.name, "status": s["status"], "report": s["report"], "path": s["path"],
                    "failed_checks": sorted({c["check"] for c in doc.get("checks", []) if c["status"] == "failed"}),
                    "reason": doc.get("reason") or doc.get("worker", {}).get("reason"),
                    "build_seconds": doc.get("timing", {}).get("build_seconds"),
                    "cache": doc.get("timing", {}).get("cache")}
        except (ValueError, OSError) as error:
            return {"candidate": path.name, "status": "inconclusive", "report": None, "path": None,
                    "failed_checks": [], "reason": str(error), "build_seconds": None, "cache": None}

    with ThreadPoolExecutor(max_workers=max(1, parallel)) as pool:
        rows = list(pool.map(one, dirs))
    counts = {k: sum(1 for r in rows if r["status"] == k) for k in ("passed", "failed", "inconclusive")}
    doc = {"schema": "qedleaf-batch/1", "created_at": datetime.now(timezone.utc).isoformat(),
           "candidates_root": str(candidates), "policy": str(Path(policy_path).resolve()),
           "protected": str(Path(protected).resolve()) if protected else None,
           "counts": counts, "rows": rows}
    output = Path(output).resolve()
    batch_id = Store(output).put("batches", doc)
    return {"batch": batch_id, "path": str(output / "batches" / f"{batch_id}.json"), "counts": counts, "rows": rows}


def format_table(result: dict) -> str:
    rows = result["rows"]
    width = max(9, *(len(r["candidate"]) for r in rows))
    lines = [f"{'candidate':{width}}  {'status':12}  {'caught by':28}  build s"]
    for r in rows:
        caught = ",".join(r["failed_checks"]) or ("-" if r["status"] == "passed" else (r["reason"] or "")[:28])
        secs = "" if r["build_seconds"] is None else f"{r['build_seconds']:.1f}"
        lines.append(f"{r['candidate']:{width}}  {r['status']:12}  {caught[:28]:28}  {secs}")
    c = result["counts"]
    lines.append(f"passed {c['passed']}  failed {c['failed']}  inconclusive {c['inconclusive']}  → batch {result['batch'][:12]}")
    return "\n".join(lines)
