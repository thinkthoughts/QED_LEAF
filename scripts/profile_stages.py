#!/usr/bin/env python3
"""Stage-level cost profile of the Gate: repeated runs, cold and warm, medians per stage.

The Gate shares nothing between runs except the toolchain and the pinned dependency trees: every run
assembles a fresh workspace and builds the protected and the candidate modules from source. "Warm"
therefore means the operating system's page cache (the toolchain's and the dependencies' `.olean`
files already in memory), and "cold" means that cache dropped first (`/proc/sys/vm/drop_caches`,
root only; recorded whether it worked). Per stage the Gate's own process records are used
(`evidence.json`, `invocation.process_records`: wall seconds, CPU seconds, peak RSS, sandboxed), so
the profile needs no instrumentation beyond what every run already writes.

Usage (one tier):
    python scripts/profile_stages.py --tier core --profile lean-4.33.1-conleche-pilot --protected protected \
        --candidate tests/redteam/r00_good --tools-dir "$QEDLEAF_TOOLS_DIR" --reps 5 --out results/profiling

Produces ``<out>/<tier>.json`` (every run's records), ``<out>/<tier>.md`` (medians per stage, cold and
warm) and ``<out>/<tier>.tex`` (the same table for the paper). Tiers for Mathlib-scale environments are
the same command with a profile that pins the Mathlib olean tree (see docs/profiling/README.md).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def drop_caches() -> bool:
    """Best effort; needs root. Returns whether the page cache was dropped."""
    if os.name != "posix":
        return False
    try:
        subprocess.run(["sync"], check=True, timeout=120)
        cmd = ["sh", "-c", "echo 3 > /proc/sys/vm/drop_caches"]
        if os.geteuid() != 0:
            cmd = ["sudo", "-n", *cmd]
        return subprocess.run(cmd, capture_output=True, timeout=120).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def one_run(profile: str, protected: Path, candidate: Path, tools_dir: str, env: dict) -> dict:
    with tempfile.TemporaryDirectory() as out:
        started = time.monotonic()
        proc = subprocess.run([sys.executable, "-m", "qed_leaf", "verify", "--profile", profile, "--protected", str(protected),
                               "--candidate", str(candidate), "--output", out, "--tools-dir", tools_dir],
                              capture_output=True, text=True, timeout=7200, env=env)
        wall = time.monotonic() - started
        summary = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {"status": "no-output"}
        evidence_file = Path(summary.get("run_dir", "")) / "evidence.json"
        evidence = json.loads(evidence_file.read_text(encoding="utf-8")) if evidence_file.is_file() else {}
    records = evidence.get("invocation", {}).get("process_records", [])
    return {"status": summary.get("status"), "wall_seconds_outer": round(wall, 3), "resources": evidence.get("resources", {}),
            "isolation": evidence.get("isolation"), "steps": [{k: r.get(k) for k in ("step", "seconds", "cpu_seconds", "max_rss_kb",
                                                                                      "sandboxed", "exit_code", "attempts")}
                                                              for r in records]}


def aggregate(runs: list[dict]) -> dict:
    """Median, min and max per stage name over the runs (a stage absent from a run is left out of its statistics)."""
    by_step: dict[str, dict[str, list[float]]] = {}
    order: list[str] = []
    for run in runs:
        for rec in run["steps"]:
            name = rec["step"]
            if name not in by_step:
                by_step[name] = {"seconds": [], "cpu_seconds": [], "max_rss_kb": []}
                order.append(name)
            for k in ("seconds", "cpu_seconds", "max_rss_kb"):
                if rec.get(k) is not None:
                    by_step[name][k].append(float(rec[k]))
    stages = {}
    for name in order:
        s = by_step[name]
        stages[name] = {k: {"median": statistics.median(v), "min": min(v), "max": max(v), "n": len(v)} if v else None
                        for k, v in s.items()}
    totals = {k: [float(r["resources"].get(k, 0)) for r in runs if r.get("resources")] for k in ("wall_seconds", "cpu_seconds", "max_rss_kb")}
    return {"stages": stages, "totals": {k: {"median": statistics.median(v), "min": min(v), "max": max(v), "n": len(v)} if v else None
                                          for k, v in totals.items()},
            "statuses": sorted({r["status"] for r in runs})}


def markdown(tier: str, agg: dict[str, dict], meta: dict) -> str:
    modes = [m for m in ("cold", "warm") if m in agg]
    names: list[str] = []
    for m in modes:
        for n in agg[m]["stages"]:
            if n not in names:
                names.append(n)
    head = "| stage | " + " | ".join(f"{m} median s | {m} peak RSS MB" for m in modes) + " |"
    lines = [f"# Stage profile: {tier}", "", "```json", json.dumps(meta, indent=1), "```", "", head,
             "|---|" + "---|---|" * len(modes)]
    for n in names:
        cells = []
        for m in modes:
            st = agg[m]["stages"].get(n)
            if not st or not st["seconds"]:
                cells += ["-", "-"]
            else:
                rss = st["max_rss_kb"]["median"] / 1024 if st["max_rss_kb"] else 0
                cells += [f"{st['seconds']['median']:.1f} ({st['seconds']['min']:.1f}-{st['seconds']['max']:.1f})", f"{rss:.0f}"]
        lines.append(f"| {n} | " + " | ".join(cells) + " |")
    tot = []
    for m in modes:
        t = agg[m]["totals"]
        tot += [f"**{t['wall_seconds']['median']:.1f}** ({t['wall_seconds']['min']:.1f}-{t['wall_seconds']['max']:.1f})" if t["wall_seconds"] else "-",
                f"**{t['max_rss_kb']['median'] / 1024:.0f}**" if t["max_rss_kb"] else "-"]
    lines.append("| **whole run** | " + " | ".join(tot) + " |")
    lines.append("")
    lines.append("Statuses seen: " + "; ".join(f"{m}: {', '.join(agg[m]['statuses'])}" for m in modes))
    return "\n".join(lines) + "\n"


def latex(tier: str, agg: dict[str, dict]) -> str:
    modes = [m for m in ("cold", "warm") if m in agg]
    names: list[str] = []
    for m in modes:
        for n in agg[m]["stages"]:
            if n not in names:
                names.append(n)
    cols = "l" + "rr" * len(modes)
    out = [f"% stage profile, tier {tier}; medians over repetitions, peak RSS in MB", f"\\begin{{tabular}}{{{cols}}}", "\\toprule",
           "stage & " + " & ".join(f"{m} s & {m} MB" for m in modes) + " \\\\", "\\midrule"]
    for n in names:
        cells = []
        for m in modes:
            st = agg[m]["stages"].get(n)
            if not st or not st["seconds"]:
                cells += ["--", "--"]
            else:
                cells += [f"{st['seconds']['median']:.1f}", f"{(st['max_rss_kb']['median'] / 1024) if st['max_rss_kb'] else 0:.0f}"]
        out.append(n.replace("_", "\\_") + " & " + " & ".join(cells) + " \\\\")
    out.append("\\midrule")
    tot = []
    for m in modes:
        t = agg[m]["totals"]
        tot += [f"{t['wall_seconds']['median']:.1f}" if t["wall_seconds"] else "--", f"{t['max_rss_kb']['median'] / 1024:.0f}" if t["max_rss_kb"] else "--"]
    out += ["whole run & " + " & ".join(tot) + " \\\\", "\\bottomrule", "\\end{tabular}"]
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tier", required=True, help="a name for the environment size, e.g. core, mathlib-narrow, mathlib-full")
    ap.add_argument("--profile", required=True)
    ap.add_argument("--protected", default=str(REPO / "protected"))
    ap.add_argument("--candidate", required=True)
    ap.add_argument("--tools-dir", default=os.environ.get("QEDLEAF_TOOLS_DIR", ""))
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--modes", default="cold,warm")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "PYTHONPATH": str(REPO)}
    meta = {"tier": args.tier, "profile": args.profile, "candidate": str(Path(args.candidate).resolve()), "reps": args.reps,
            "platform": platform.platform(), "machine": platform.machine(), "cpus": os.cpu_count(),
            "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip(),
            "ci_run_id": os.environ.get("GITHUB_RUN_ID"), "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "load_average_at_start": os.getloadavg() if hasattr(os, "getloadavg") else None, "cache_dropped": {}}
    runs: dict[str, list[dict]] = {}
    for mode in [m for m in args.modes.split(",") if m]:
        runs[mode] = []
        for i in range(args.reps):
            if mode == "cold":
                dropped = drop_caches()
                meta["cache_dropped"].setdefault(mode, []).append(dropped)
            run = one_run(args.profile, Path(args.protected).resolve(), Path(args.candidate).resolve(), args.tools_dir, env)
            runs[mode].append(run)
            wall = run["resources"].get("wall_seconds")
            print(f"{args.tier} {mode} rep {i + 1}/{args.reps}: {run['status']} wall={wall} s outer={run['wall_seconds_outer']} s", flush=True)
            (out / f"{args.tier}.json").write_text(json.dumps({"meta": meta, "runs": runs}, indent=1), encoding="utf-8")
    agg = {m: aggregate(r) for m, r in runs.items() if r}
    (out / f"{args.tier}.md").write_text(markdown(args.tier, agg, meta), encoding="utf-8")
    (out / f"{args.tier}.tex").write_text(latex(args.tier, agg), encoding="utf-8")
    print(markdown(args.tier, agg, meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
