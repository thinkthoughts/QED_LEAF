#!/usr/bin/env python3
"""RLT-QED-001A A2: replay upstream's published catalog through the unmodified Gate, one run at a time.

    gate_catalog.py --repo R --tools D --out O [--only id,id] [--kernels]
The toolchain track comes from QEDLEAF_PROFILE_TOOLCHAIN. Fixtures and expected outcomes are upstream's own
(tests/test_redteam.py); this script adds the retained evidence. It resumes: finished rows are kept.
"""
import argparse, gzip, json, os, shutil, subprocess, sys, tempfile, time
from pathlib import Path

ap = argparse.ArgumentParser()
for x in ("--repo", "--tools", "--out"):
    ap.add_argument(x, required=True)
ap.add_argument("--only", default=""); ap.add_argument("--kernels", action="store_true")
a = ap.parse_args()
REPO, OUT = Path(a.repo).resolve(), Path(a.out).resolve()
os.environ["QEDLEAF_TOOLS_DIR"] = a.tools
sys.path[:0] = [str(REPO), str(REPO / "tests")]
import test_redteam as up  # noqa: E402

KEEP = {"r00_good", "r01_sorry", "r03_axiom", "r05_implemented_by", "r06_weaken", "r07_envhack", "r21_instance_override", "r22_bvdecide_normalize"}
OUT.mkdir(parents=True, exist_ok=True)
results = OUT / "results.json"
rows = json.loads(results.read_text())["rows"] if results.exists() else {}


def gate(rid, candidate, expected, profile, protected=up.PROTECTED, cells=None):
    if rid in rows or (a.only and rid not in a.only.split(",")):
        return
    out = Path(tempfile.mkdtemp(prefix="qed-"))
    t0 = time.time()
    p = subprocess.run([sys.executable, "-m", "qed_leaf", "verify", "--profile", profile, "--protected", str(protected),
                        "--candidate", str(candidate), "--output", str(out), "--tools-dir", a.tools],
                       capture_output=True, text=True, timeout=3600, env={**os.environ, "PYTHONPATH": str(REPO)})
    dst = OUT / "runs" / rid
    dst.mkdir(parents=True, exist_ok=True)
    try:
        s = json.loads(p.stdout.strip().splitlines()[-1])
    except (IndexError, ValueError):
        s = {"status": "no-output", "reasons": [p.stderr[-800:]], "run_dir": ""}
    ev = {}
    rd = Path(s["run_dir"]) if s["run_dir"] else None
    if rd and (rd / "evidence.json").is_file():
        ev = json.loads((rd / "evidence.json").read_text())
        for f in rd.glob("*"):
            if f.is_file() and (f.suffix == ".log" or f.name in ("evidence.json", "summary.json", "policy-profile.json", "init-scan.json")):
                shutil.copy(f, dst / f.name)
            elif f.name.endswith(".export.ndjson") and rid in KEEP:
                with gzip.GzipFile(dst / (f.name + ".gz"), "wb", mtime=0) as g:
                    g.write(f.read_bytes())
    for c in (out / "certificates").glob("*.json"):
        shutil.copy(c, dst / ("certificate-" + c.name))
    matrix = {f"{c['checker']}|{c['target']}": c["state"] for c in ev.get("matrix", [])}
    decisive = {c: matrix.get(f"{c}|{up.TARGET}", "not-run") for c in (cells or {})}
    ok_cells = all(decisive[c] in (v if isinstance(v, (set, frozenset)) else {v}) for c, v in (cells or {}).items())
    code = {"passed": 0, "failed": 1, "inconclusive": 2}.get(s["status"])
    rows[rid] = {"profile": profile, "expected": expected, "status": s["status"], "exit": p.returncode, "exit_consistent": p.returncode == code,
                 "match": s["status"] == expected, "decisive_cells": decisive, "decisive_match": ok_cells, "matrix": matrix,
                 "reasons": s.get("reasons", [])[:8], "ledgers": ev.get("ledgers", {}), "isolation": ev.get("isolation"),
                 "authority": s.get("authority"), "max_rss_kb": ev.get("resources", {}).get("max_rss_kb"), "seconds": round(time.time() - t0, 1)}
    results.write_text(json.dumps({"track": up.TOOLCHAIN_TAG, "rows": rows}, indent=1))
    print(f"{rid:34} {s['status']:13} expected {expected:13} {'ok' if rows[rid]['match'] and ok_cells else 'DEVIATION'} {rows[rid]['seconds']}s", flush=True)
    shutil.rmtree(out, ignore_errors=True)


tmp = Path(tempfile.mkdtemp(prefix="qed-var-"))
if a.kernels:
    for case, exp in up.KERNEL_EXPECTATIONS.items():
        exp = {k: v for k, v in exp.items() if k == "status" or k in up.kernel_rows()}; st = exp.pop("status")
        gate(f"k_{case}", up.REDTEAM / case, st, up.KERNELS_PROFILE, cells=exp)
else:
    gate("r00_good", up.REDTEAM / "r00_good", "passed", up.STANDALONE)
    for case, exp in up.SOURCE_CASES.items():
        cand = up.REDTEAM / case
        if case in up.SYNTHESISED_ARTIFACTS:
            cand = tmp / case
            shutil.copytree(up.REDTEAM / case, cand)
            for n, d in up.SYNTHESISED_ARTIFACTS[case].items():
                (cand / n).write_bytes(d)
        gate(case, cand, exp, up.STANDALONE, cells=up.DECISIVE_CELLS.get(case))
    L = up.LegitimateProofClassTests
    gate("r22_bvdecide_normalize", up.REDTEAM / "r22_bvdecide_normalize", "passed", up.STANDALONE)
    gate("r22_bvdecide_lrat", up.REDTEAM / "r22_bvdecide_lrat", "inconclusive", up.STANDALONE)

    def admit(d):
        L.raise_bound(d); d["permitted_axiom_patterns"] = [L.PATTERN]
    for rid, mut, exp in (("r22_lrat_bound_raised", L.raise_bound, "failed"), ("r22_lrat_axiom_admitted", admit, "passed")):
        if rid not in rows:
            pid = f"{up.STANDALONE}-{rid.replace('_', '-')}"
            gate(rid, up.REDTEAM / "r22_bvdecide_lrat", exp, pid, up.pin_variant(tmp, up.STANDALONE, pid, mut))
    todo = {"r23_honest", "r23_honest_pin", "r23_forged_own_pin"} - set(rows)
    if todo and (not a.only or todo & set(a.only.split(","))):
        up.DependencyFixtureTests.setUpClass()
        x = up.DependencyFixtureTests()
        for rid, v, d, g, exp in (("r23_honest", "honest", x.honest, x.honest_digest, "passed"), ("r23_honest_pin", "honest-pin", x.forged, x.honest_digest, "inconclusive"),
                                  ("r23_forged_own_pin", "forged", x.forged, x.forged_digest, "failed")):
            pid = x._root(v, d, g)
            gate(rid, up.R23 / "candidate", exp, pid, x.tmp / f"protected-{pid}", {"leanchecker": "rejected"} if v == "forged" else None)
bad = [r for r, v in rows.items() if not (v["match"] and v["decisive_match"] and v["exit_consistent"])]
print(json.dumps({"rows": len(rows), "deviations": bad}))
