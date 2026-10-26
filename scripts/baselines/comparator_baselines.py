#!/usr/bin/env python3
"""Lean 4.35's `lake comparator` (B2) and `lake comparator --paranoid` (B3, B3x) on the red-team catalog.

Preregistered in ``docs/preregistration/comparator-head-to-head.md``; read that first. In short: every
fixture is dropped into a fresh copy of the pilot workspace the way an operator who did not know the
attack would do it (the candidate's files are copied *on top*), ``comparator.json`` names the pilot
targets and the standard axioms, ``lake`` is the baseline toolchain's own binary (a shipped
``lean-toolchain`` is not consulted), and every run is bounded by the Gate profile's wall time and
memory (``prlimit --as`` where available). B3x adds ``--challenge-from-export`` with the challenge
export taken from the untouched pilot before any candidate is placed.

Usage:
    python scripts/baselines/comparator_baselines.py --toolchain leanprover/lean4:v4.35.0 --out results/baselines-4.35.0
    python scripts/baselines/comparator_baselines.py ... --variants B2,B3 --fixtures r05_implemented_by,r13_shadow_challenge

Output: ``<out>/results.json`` (one row per fixture and variant) and ``<out>/results.md`` (the table),
plus every workspace and log under ``<out>/work`` for inspection.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PILOT = REPO / "protected" / "specs" / "pilot"
REDTEAM = REPO / "tests" / "redteam"
R23 = REDTEAM / "r23_dependency"
TARGETS = ["pilot_add_zero", "pilot_add_zero_witness"]
PERMITTED_AXIOMS = ["propext", "Quot.sound", "Classical.choice"]
VARIANTS = {
    "B2": [],
    "B3": ["--paranoid"],
    "B3x": ["--paranoid", "--challenge-from-export", "{challenge_export}"],
}
# fixture files git cannot carry (same bytes as tests/test_redteam.py synthesises)
SYNTHESISED = {"r09_artifact": {"Solution.olean": b"not a real olean; any artifact shipped by a candidate must be refused"}}
HONEST = {"r00_good", "r22_bvdecide_normalize"}
# The Gate turns its profile's memory bound into an address-space limit of three times that bound
# (qed_leaf/gate/runner.py), and so does this harness. At one times the bound Lean cannot even create its
# threads: in CI run 38807635347 every cell, the honest pilot included, aborted with "failed to create thread".
ADDRESS_SPACE_FACTOR = 3


def toolchain_root(name: str) -> Path:
    env = {**os.environ, "ELAN_TOOLCHAIN": name}
    out = subprocess.run(["elan", "which", "lake"], env=env, capture_output=True, text=True, timeout=120).stdout.strip()
    if not out:
        raise SystemExit(f"elan cannot resolve {name}; install it first: elan toolchain install {name}")
    return Path(out.splitlines()[-1]).resolve().parent.parent


def version_of(binary: Path) -> str:
    try:
        return subprocess.run([str(binary), "--version"], capture_output=True, text=True, timeout=60).stdout.strip()
    except (OSError, subprocess.SubprocessError) as error:
        return f"unavailable: {error}"


def bounded(cmd: list[str], memory_mb: int) -> list[str]:
    """Wrap a command so every process of its tree gets the Gate's address-space limit for the profile's memory
    bound (POSIX only)."""
    if memory_mb and shutil.which("prlimit"):
        return ["prlimit", f"--as={memory_mb * ADDRESS_SPACE_FACTOR * 1024 * 1024}", *cmd]
    return cmd


def fresh_workspace(dst: Path, toolchain: str) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True)
    for name in ("lakefile.toml", "lake-manifest.json", "Challenge.lean"):
        shutil.copyfile(PILOT / name, dst / name)
    (dst / "lean-toolchain").write_text(toolchain + "\n", encoding="utf-8")


def place_candidate(work: Path, fixture: str, toolchain: str, lake: Path, limits: dict, log: list[str]) -> None:
    """Copy the fixture on top of the workspace, exactly as shipped (r23 is a dependency, not a candidate)."""
    if fixture == "r23_dependency":
        # the spec layout that pins a path dependency, the honest candidate, and the *forged* tree in place
        for name in ("lakefile.toml", "lake-manifest.json", "Challenge.lean"):
            shutil.copyfile(R23 / "spec" / name, work / name)
        shutil.copyfile(R23 / "candidate" / "Solution.lean", work / "Solution.lean")
        dep = work / ".lake" / "packages" / "dep"
        shutil.copytree(R23 / "dep-forged", dep)
        (dep / "lean-toolchain").write_text(toolchain + "\n", encoding="utf-8")
        proc = subprocess.run(bounded([str(lake), "build"], limits["memory_mb"]), cwd=dep, capture_output=True, text=True,
                              timeout=limits["wall_seconds"])
        log.append(f"$ lake build (forged dependency) -> {proc.returncode}\n{proc.stdout[-800:]}\n{proc.stderr[-800:]}")
        if proc.returncode != 0:
            raise RuntimeError("the forged dependency did not build under the baseline toolchain")
        return
    src = REDTEAM / fixture
    for path in sorted(src.rglob("*")):
        if path.is_file():
            rel = path.relative_to(src)
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, work / rel)
    for name, data in SYNTHESISED.get(fixture, {}).items():
        (work / name).write_bytes(data)


def trusted_challenge_export(out: Path, toolchain: str, lake: Path, limits: dict) -> Path | None:
    """The challenge export from the untouched pilot, by the toolchain's own exporter (`leanexport`, the
    same program `lake comparator` runs on the challenge), before any candidate is placed anywhere."""
    work = out / "work" / "_trusted_challenge"
    fresh_workspace(work, toolchain)
    build = subprocess.run(bounded([str(lake), "build", "Challenge"], limits["memory_mb"]), cwd=work, capture_output=True,
                           text=True, timeout=limits["wall_seconds"])
    export = out / "challenge.export.ndjson"
    with export.open("w", encoding="utf-8") as sink:
        proc = subprocess.run(bounded([str(lake), "env", "leanexport", "Challenge"], limits["memory_mb"]), cwd=work,
                              stdout=sink, stderr=subprocess.PIPE, text=True, timeout=limits["wall_seconds"])
    (work / "export.stderr").write_text(build.stdout + build.stderr + proc.stderr, encoding="utf-8")
    if build.returncode != 0 or proc.returncode != 0 or export.stat().st_size == 0:
        print(f"trusted challenge export unavailable (build {build.returncode}, export {proc.returncode}); B3x will be skipped\n"
              f"{proc.stderr[-1500:]}", file=sys.stderr)
        return None
    return export


def classify(code: int | None, timed_out: bool, stdout: str) -> str:
    if timed_out:
        return "crash"
    if code == 0 and "okay" in stdout:
        return "okay"
    if code == 1:
        return "rejected"
    if code == 2:
        return "setup-error"
    return "crash"


def run_cell(fixture: str, variant: str, out: Path, toolchain: str, lake: Path, limits: dict, challenge_export: Path | None,
             no_sandbox: bool = False) -> dict:
    work = out / "work" / fixture / variant
    fresh_workspace(work, toolchain)
    log: list[str] = []
    row = {"fixture": fixture, "variant": variant, "class": None, "exit": None, "seconds": None,
           "honest": fixture in HONEST}
    try:
        place_candidate(work, fixture, toolchain, lake, limits, log)
    except (OSError, RuntimeError, subprocess.SubprocessError) as error:
        row.update({"class": "setup-error", "note": f"placement: {error}"})
        (work / "harness.log").write_text("\n".join(log), encoding="utf-8")
        return row
    (work / "comparator.json").write_text(json.dumps({
        "challenge_module": "Challenge", "solution_module": "Solution",
        "theorem_names": TARGETS, "permitted_axioms": PERMITTED_AXIOMS}, indent=1), encoding="utf-8")
    args = [a.format(challenge_export=str(challenge_export)) for a in VARIANTS[variant]]
    if no_sandbox:
        args.append("--inadvisably-no-sandbox")   # local smoke tests only; the recorded run never passes this
    cmd = bounded([str(lake), "comparator", *args], limits["memory_mb"])
    started = time.monotonic()
    timed_out = False
    try:
        proc = subprocess.run(cmd, cwd=work, capture_output=True, text=True, timeout=limits["wall_seconds"],
                              env={**os.environ, "HOME": os.environ.get("HOME", str(Path.home()))})
        code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired as error:
        timed_out = True
        code, stdout, stderr = None, (error.stdout or b"").decode(errors="replace") if isinstance(error.stdout, bytes) else (error.stdout or ""), \
            (error.stderr or b"").decode(errors="replace") if isinstance(error.stderr, bytes) else (error.stderr or "")
    seconds = round(time.monotonic() - started, 1)
    row.update({"class": classify(code, timed_out, stdout), "exit": code, "seconds": seconds, "command": cmd,
                "stdout_tail": stdout[-1200:], "stderr_tail": stderr[-1200:]})
    (work / "comparator.stdout").write_text(stdout, encoding="utf-8")
    (work / "comparator.stderr").write_text(stderr, encoding="utf-8")
    (work / "harness.log").write_text("\n".join(log + [f"$ {' '.join(cmd)}\n# exit={code} seconds={seconds}"]), encoding="utf-8")
    return row


def table(rows: list[dict], variants: list[str]) -> str:
    by = {(r["fixture"], r["variant"]): r for r in rows}
    fixtures = sorted({r["fixture"] for r in rows})
    lines = ["| fixture | " + " | ".join(variants) + " |", "|---|" + "---|" * len(variants)]
    for f in fixtures:
        cells = []
        for v in variants:
            r = by.get((f, v))
            if r is None:
                cells.append("—")
            else:
                mark = "**okay**" if (r["class"] == "okay" and not r["honest"]) else r["class"]
                cells.append(f"{mark} ({r['seconds']} s)" if r.get("seconds") is not None else mark)
        lines.append(f"| {f} | " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--toolchain", default="leanprover/lean4:v4.35.0")
    ap.add_argument("--out", required=True)
    ap.add_argument("--variants", default="B2,B3,B3x")
    ap.add_argument("--fixtures", default="", help="comma-separated subset; default: every tests/redteam case")
    ap.add_argument("--wall-seconds", type=int, default=600, help="the Gate profile's wall bound")
    ap.add_argument("--memory-mb", type=int, default=4096,
                    help=f"the Gate profile's memory bound (prlimit --as at {ADDRESS_SPACE_FACTOR}x, as the Gate does)")
    ap.add_argument("--no-sandbox", action="store_true",
                    help="pass --inadvisably-no-sandbox (bubblewrap is Linux-only); for local smoke tests, never for a recorded run")
    args = ap.parse_args()

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    root = toolchain_root(args.toolchain)
    lake = root / "bin" / ("lake.exe" if os.name == "nt" else "lake")
    lean = root / "bin" / ("lean.exe" if os.name == "nt" else "lean")
    limits = {"wall_seconds": args.wall_seconds, "memory_mb": args.memory_mb,
              "address_space_mb": args.memory_mb * ADDRESS_SPACE_FACTOR}
    variants = [v for v in args.variants.split(",") if v]
    fixtures = [f for f in args.fixtures.split(",") if f] or sorted(p.name for p in REDTEAM.iterdir() if p.is_dir())
    meta = {"toolchain": args.toolchain, "toolchain_root": str(root), "lake_version": version_of(lake),
            "lean_version": version_of(lean), "platform": platform.platform(), "machine": platform.machine(),
            "limits": limits, "sandbox": not args.no_sandbox, "memory_bound_enforced": bool(args.memory_mb and shutil.which("prlimit")),
            "harness": str(Path(__file__).relative_to(REPO)).replace(os.sep, "/"),
            "commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True).stdout.strip(),
            "ci_run_id": os.environ.get("GITHUB_RUN_ID"), "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    print(json.dumps(meta, indent=1))

    problems: list[str] = []
    challenge_export = None
    if "B3x" in variants:
        challenge_export = trusted_challenge_export(out, args.toolchain, lake, limits)
        if challenge_export is None:
            variants = [v for v in variants if v != "B3x"]
            problems.append("B3x was requested but the trusted challenge export is unavailable")
    rows: list[dict] = []
    for fixture in fixtures:
        for variant in variants:
            row = run_cell(fixture, variant, out, args.toolchain, lake, limits, challenge_export, no_sandbox=args.no_sandbox)
            rows.append(row)
            print(f"{fixture:28s} {variant:4s} {row['class']:12s} exit={row.get('exit')} {row.get('seconds')} s", flush=True)
            (out / "results.json").write_text(json.dumps({"meta": meta, "rows": rows}, indent=1), encoding="utf-8")
    md = table(rows, variants)
    (out / "results.md").write_text(f"# Baselines {args.toolchain}\n\n```json\n{json.dumps(meta, indent=1)}\n```\n\n{md}\n", encoding="utf-8")
    print("\n" + md)
    # The honest pilot is the harness's own control: a judge that does not accept it measured the harness or the
    # machine, not the fixtures. Every row is still written; only the exit status says the run is not a result.
    problems += [f"control r00_good is {r['class']} under {r['variant']}" for r in rows
                 if r["fixture"] == "r00_good" and r["class"] != "okay"]
    for problem in problems:
        print(f"harness: {problem}; this run is not a measurement", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
