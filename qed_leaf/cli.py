from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .model import DEFAULT_TOOLCHAIN, digest, release
from .store import Store
from .worker import DEFAULT_MEMORY_MB


def _default_policy() -> dict:
    return {"schema": 2, "targets": ["pilot"],
            "permitted_axioms": ["propext", "Quot.sound", "Classical.choice"],
            "required_checkers": ["lean-build", "target-exists", "axiom-policy", "sorry-free"],
            "track": "completed-proof", "toolchain": DEFAULT_TOOLCHAIN,
            "limits": {"wall_seconds": 300, "memory_mb": DEFAULT_MEMORY_MB, "max_files": 100,
                       "max_source_bytes": 2097152, "jobs": 2}}


def init_project(args: argparse.Namespace) -> int:
    root = Path(args.directory).resolve()
    root.mkdir(parents=True, exist_ok=True)
    source = root / "source"
    source.mkdir(exist_ok=True)
    (source / "Pilot.lean").write_text("/-- A complete, kernel-checked pilot target. -/\ntheorem pilot : True := by trivial\n", encoding="utf-8")
    (root / "qed-leaf-policy.json").write_text(json.dumps(_default_policy(), indent=2) + "\n", encoding="utf-8")
    print(f"Created {source / 'Pilot.lean'} and {root / 'qed-leaf-policy.json'}")
    return 0


def _analysis_kwargs(args: argparse.Namespace) -> dict:
    return dict(timeout=args.timeout, memory_mb=args.memory_mb, jobs=args.jobs, cache=not args.no_cache,
                include=args.include or None, probe_vacuity=getattr(args, "probe_vacuity", False))


def analyze(args: argparse.Namespace) -> int:
    from .analyze import run_analysis
    summary = run_analysis(Path(args.source), Path(args.policy), Path(args.output),
                           Path(args.protected) if args.protected else None, local_trust=args.local_trust,
                           all_theorems=args.all_theorems, **_analysis_kwargs(args))
    if args.format == "diagnostics":
        from . import diagnostics
        for d in diagnostics.build(summary["report_doc"], Path(args.source), summary.get("files", {})):
            print(diagnostics.format_line(d))
        print(diagnostics.summary_line(summary))
    else:
        print(json.dumps({k: v for k, v in summary.items() if k not in ("report_doc", "files")}))
    return 0 if summary["status"] == "passed" else 2


def vscode_init(args: argparse.Namespace) -> int:
    from .integrations import vscode
    result = vscode.init(Path(args.project), force=args.force)
    for path in result["written"]:
        print(f"wrote  {path}")
    for path in result["kept"]:
        print(f"kept   {path} (exists; use --force to overwrite)")
    for note in result["notes"]:
        print(f"note   {note}")
    print("next   open the project in VS Code, then Terminal > Run Task > 'QED_LEAF: verify current file'")
    return 0


def deps_pin(args: argparse.Namespace) -> int:
    from .integrations import vscode
    result = vscode.pin(Path(args.project), Path(args.policy) if args.policy else None)
    print(f"pinned {result['dependencies']} dependency tree(s) in {result['policy']}"
          + (f"; changed: {', '.join(result['changed'])}" if result["changed"] else "; unchanged"))
    return 0


def batch(args: argparse.Namespace) -> int:
    from .batch import format_table, run_batch
    result = run_batch(Path(args.candidates), Path(args.policy), Path(args.output),
                       Path(args.protected) if args.protected else None, parallel=args.parallel, **_analysis_kwargs(args))
    print(format_table(result), file=sys.stderr)
    print(json.dumps({k: v for k, v in result.items() if k != "rows"} | {"rows": [{k: r[k] for k in ("candidate", "status", "report")} for r in result["rows"]]}))
    return 0 if result["counts"]["passed"] == len(result["rows"]) else 2


def redteam(args: argparse.Namespace) -> int:
    from .redteam import ARMS, run_redteam
    arms = tuple(args.arms) if args.arms else ARMS
    result = run_redteam(Path(args.source), Path(args.policy), Path(args.output),
                         Path(args.protected) if args.protected else None, arms=arms, **_analysis_kwargs(args))
    lines = [f"{'arm':13} {'status':13} {'expected':11} {'verdict':17} caught by"]
    for arm, m in result["arms"].items():
        lines.append(f"{arm:13} {m['status']:13} {m['expected']:11} {m['verdict']:17} {','.join(m['caught_by']) or '-'}"
                     + (f"   ({m['note']})" if m.get("note") else ""))
    print("\n".join(lines), file=sys.stderr)
    print(json.dumps(result))
    return 0 if result["all_discriminated"] else 2


def review(args: argparse.Namespace) -> int:
    """Attach a human fidelity decision to a report. Never changes the report (content-addressed)."""
    path = Path(args.report).resolve()
    report = json.loads(path.read_text(encoding="utf-8"))
    if digest(report) != path.stem:
        print(json.dumps({"status": "refused", "reason": "report integrity check failed"}), file=sys.stderr)
        return 2
    fidelity = "expert-reviewed-match" if args.decision == "match" else "expert-reviewed-mismatch"
    record = {"schema": "qedleaf-review/1", "report": path.stem, "reviewer": args.reviewer, "decision": args.decision,
              "mathematical_fidelity": fidelity, "note": args.note or "", "created_at": datetime.now(timezone.utc).isoformat(),
              "formal_verification": report.get("formal_verification"), "track": report.get("policy", {}).get("track")}
    store = Store(path.parent.parent)
    review_id = store.put("reviews", record)
    releasable = release(report.get("formal_verification", ""), fidelity, record["track"] or "")
    print(json.dumps({"status": "recorded", "review": review_id, "releasable": releasable,
                      "path": str(path.parent.parent / "reviews" / f"{review_id}.json")}))
    return 0


def adapt(args: argparse.Namespace) -> int:
    if args.system == "qedsoft":
        from .integrations import qedsoft
        if args.report:
            doc = qedsoft.adapt_file(Path(args.report))
        else:
            from .analyze import run_analysis
            summary = run_analysis(Path(args.source), Path(args.policy), Path(args.output),
                                   Path(args.protected) if args.protected else None, local_trust=True,
                                   **_analysis_kwargs(args))
            report = summary["report_doc"]
            report["_id"] = summary["report"]
            doc = qedsoft.adapt(report)
        print(json.dumps(doc, indent=2))
        return 0 if doc["status"] == "PROVED" else 2
    print(json.dumps({"status": "error", "reason": f"unknown system {args.system}"}), file=sys.stderr)
    return 2


def _add_analysis_args(p: argparse.ArgumentParser, with_source: bool = True) -> None:
    if with_source:
        p.add_argument("--source", required=True)
    p.add_argument("--policy", required=True)
    p.add_argument("--output", default=".qed-leaf")
    p.add_argument("--protected", help="protected specification directory (enables statement-match / definition-hole / protected-audit)")
    p.add_argument("--timeout", type=float, default=None, help="wall seconds per Lean invocation (default: policy limits)")
    p.add_argument("--memory-mb", type=int, default=None, help="Lean -M limit in MiB (default: policy limits)")
    p.add_argument("--jobs", type=int, default=None, help="parallel module compilation within a wave (default: policy limits)")
    p.add_argument("--no-cache", action="store_true", help="do not reuse cached oleans/facts under <output>/cache")
    p.add_argument("--include", action="append", help="glob of Lean files to snapshot (repeatable; default **/*.lean)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="qed-leaf", description="Evidence-based Lean verification reports")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init", help="create a runnable pilot project")
    init.add_argument("directory", nargs="?", default=".")
    init.set_defaults(func=init_project)

    a = sub.add_parser("analyze", help="analyze a Lean source snapshot")
    _add_analysis_args(a)
    a.add_argument("--local-trust", action="store_true", help="acknowledge this curated source is trusted")
    a.add_argument("--probe-vacuity", action="store_true", help="run the vacuity probe even if the policy does not require it")
    a.add_argument("--all-theorems", action="store_true",
                   help="check every user-written theorem of the snapshot (the policy's targets may then be empty)")
    a.add_argument("--format", choices=["json", "diagnostics"], default="json",
                   help="json summary (default) or file:line:col diagnostics for editors and CI")
    a.set_defaults(func=analyze)

    vs = sub.add_parser("vscode", help="VS Code integration")
    vss = vs.add_subparsers(dest="vscode_command", required=True)
    vi = vss.add_parser("init", help="write .vscode/tasks.json and a local qed-leaf-policy.json for a Lean project")
    vi.add_argument("project", nargs="?", default=".")
    vi.add_argument("--force", action="store_true", help="overwrite existing tasks.json / policy")
    vi.set_defaults(func=vscode_init)

    dp = sub.add_parser("deps", help="dependency pins")
    dps = dp.add_subparsers(dest="deps_command", required=True)
    pn = dps.add_parser("pin", help="re-digest the project's Lake build trees into the policy (after lake build)")
    pn.add_argument("--project", default=".")
    pn.add_argument("--policy", help="policy file (default: <project>/qed-leaf-policy.json)")
    pn.set_defaults(func=deps_pin)

    b = sub.add_parser("batch", help="analyze every candidate directory under --candidates (shared cache, aggregate report)")
    b.add_argument("--candidates", required=True)
    _add_analysis_args(b, with_source=False)
    b.add_argument("--parallel", type=int, default=1, help="candidates analyzed concurrently")
    b.set_defaults(func=batch)

    r = sub.add_parser("redteam", help="derive sorry/axiom/native_decide/substitution arms from an honest candidate and run each")
    _add_analysis_args(r)
    r.add_argument("--arms", nargs="+", choices=["honest", "sorry", "axiom", "native", "substitution"])
    r.set_defaults(func=redteam)

    rv = sub.add_parser("review", help="record a human mathematical-fidelity decision for a report")
    rv.add_argument("--report", required=True)
    rv.add_argument("--reviewer", required=True)
    rv.add_argument("--decision", required=True, choices=["match", "mismatch"])
    rv.add_argument("--note")
    rv.set_defaults(func=review)

    ad = sub.add_parser("adapt", help="present a result in another system's vocabulary")
    ad.add_argument("system", choices=["qedsoft"])
    ad.add_argument("--report", help="an existing analyzer report to translate")
    ad.add_argument("--source")
    ad.add_argument("--policy")
    ad.add_argument("--output", default=".qed-leaf")
    ad.add_argument("--protected")
    ad.add_argument("--timeout", type=float, default=None)
    ad.add_argument("--memory-mb", type=int, default=None)
    ad.add_argument("--jobs", type=int, default=None)
    ad.add_argument("--no-cache", action="store_true")
    ad.add_argument("--include", action="append")
    ad.set_defaults(func=adapt)

    from .advisor import cli as advisor_cli
    from .gate import cli as gate_cli
    gate_cli.register(sub)
    advisor_cli.register(sub)
    args = parser.parse_args(argv)
    if args.command == "adapt" and not args.report and not (args.source and args.policy):
        parser.error("adapt needs --report, or --source and --policy")
    try:
        return args.func(args)
    except (OSError, ValueError, KeyError) as error:
        print(json.dumps({"status": "inconclusive", "reason": str(error)}), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
