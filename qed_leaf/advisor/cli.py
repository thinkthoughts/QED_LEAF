"""Advisor CLI: lints, STALE check, mutation preview, statement fidelity. Advisory only."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ..gate import export as export_mod
from ..gate import profile as profile_mod
from . import fidelity, lints, mutation, stale


def advise(args: argparse.Namespace) -> int:
    prof = profile_mod.load(Path(args.profile))
    findings = []
    if args.export:
        exp = export_mod.parse(Path(args.export).read_text(encoding="utf-8"), prof.doc["exporter"]["format_version"])
        findings = [f.to_json() for f in lints.lint_from_export(prof.doc, exp)]
    result = {"profile": prof.id, "findings": findings, "note": "advisory only; never a release decision"}
    if args.certificate and args.candidate:
        result["stale"] = stale.is_stale(Path(args.certificate), Path(args.candidate),
                                         Path(args.protected_spec) if args.protected_spec else Path(args.candidate),
                                         prof.doc["candidate"]["modules"],
                                         prof.doc["candidate"].get("source_roots", []))
    print(json.dumps(result, indent=2))
    return 0


def mutate_preview(args: argparse.Namespace) -> int:
    source = Path(args.source).read_text(encoding="utf-8")
    muts = mutation.generate_mutants(source)
    print(json.dumps({"count": len(muts), "operators": [label for _, label, _ in muts],
                      "note": "advisory; run each mutant through the Gate to classify killed/survived"}, indent=2))
    return 0


def mutate(args: argparse.Namespace) -> int:
    """Semantic mutation of the definitions a target depends on (advisory)."""
    from ..analyze import load_policy, resolve_dependencies
    from ..model import policy_limits
    from ..worker import snapshot
    policy = load_policy(Path(args.policy))
    limits = policy_limits(policy)
    files = snapshot(Path(args.source), include=policy.get("include", ["**/*.lean"]), limits=limits)
    definitions = args.definitions or policy.get("mutation_targets") or [d["name"] for d in policy.get("definitions", [])]
    if not definitions:
        print(json.dumps({"status": "inconclusive", "reason": "no definitions to mutate: pass --definitions or set mutation_targets/definitions in the policy"}))
        return 2
    output = Path(args.output).resolve()
    results = {}
    for target in (args.targets or policy["targets"]):
        results[target] = mutation.run_semantic_mutation(
            files, target, definitions, max_positions=args.max_positions, timeout=limits["wall_seconds"],
            memory_mb=limits["memory_mb"], toolchain=policy["toolchain"],
            dependencies=resolve_dependencies(policy, Path(args.policy).resolve().parent),
            cache_dir=None if args.no_cache else output / "cache", jobs=limits["jobs"], run_root=output / "runs")
    doc = {"schema": "qedleaf-mutation/1", "targets": results, "note": "advisory; a survivor is a weak-specification signal, never a verdict"}
    print(json.dumps(doc, indent=2))
    return 0


def _fidelity_setup(args: argparse.Namespace) -> tuple[dict, dict, dict, Path, dict]:
    from ..analyze import load_policy, resolve_dependencies
    from ..model import policy_limits
    from ..worker import snapshot
    policy = load_policy(Path(args.policy))
    limits = policy_limits(policy)
    files = snapshot(Path(args.source), include=policy.get("include", ["**/*.lean"]), limits=limits)
    output = Path(args.output).resolve()
    run_kwargs = {"memory_mb": limits["memory_mb"], "toolchain": policy["toolchain"],
                  "dependencies": resolve_dependencies(policy, Path(args.policy).resolve().parent),
                  "cache_dir": None if args.no_cache else output / "cache", "jobs": limits["jobs"], "run_root": output / "runs"}
    return policy, limits, files, output, run_kwargs


def equiv(args: argparse.Namespace) -> int:
    """Relate candidate statements to gold statements (advisory)."""
    pairs = []
    for spec in args.pair:
        cand, sep, gold = spec.partition("=")
        if not sep or not cand or not gold:
            print(json.dumps({"status": "inconclusive", "reason": f"--pair expects CANDIDATE=GOLD, got {spec!r}"}))
            return 2
        pairs.append((cand, gold))
    _, limits, files, _, kw = _fidelity_setup(args)
    result = fidelity.check_equivalence(files, pairs, budget=args.budget, timeout=max(limits["wall_seconds"], 600), **kw)
    doc = {"schema": "qedleaf-equivalence/1", "status": result["status"],
           "pairs": result.get("rows", []), **({"reason": result.get("reason"), "detail": result.get("detail")}
                                                if result["status"] != "passed" else {}),
           "note": "advisory; 'equivalent' is a kernel-checked logic-level proof in both directions, 'unknown' is not evidence of a difference"}
    print(json.dumps(doc, indent=2))
    return 0 if result["status"] == "passed" else 2


def _write_fidelity_reports(report_dir: Path, doc: dict) -> list[str]:
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "fidelity.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False), encoding="utf-8")
    (report_dir / "fidelity.md").write_text(fidelity.render_markdown(doc["summary"]), encoding="utf-8")
    (report_dir / "fidelity-tables.tex").write_text(fidelity.render_latex_tables(doc["summary"]), encoding="utf-8")
    return [str(report_dir / n) for n in ("fidelity.json", "fidelity.md", "fidelity-tables.tex")]


def fidelity_bench(args: argparse.Namespace) -> int:
    """Mistranslation benchmark: mutate the targets' statements and score every checker (advisory)."""
    if args.rescore:
        # the rows are kernel-checked facts and stay as they are; only the statistics are recomputed, without Lean
        path = Path(args.rescore).resolve()
        stored = json.loads(path.read_text(encoding="utf-8"))
        if stored.get("schema") != "qedleaf-fidelity/1" or not isinstance(stored.get("rows"), list):
            print(json.dumps({"schema": "qedleaf-fidelity/1", "status": "inconclusive",
                              "reason": f"{path} is not a fidelity-bench result"}, indent=2))
            return 2
        doc = {**stored, "summary": fidelity.score(stored["rows"])}
        reports = _write_fidelity_reports(Path(args.report_dir).resolve() if args.report_dir else path.parent, doc)
        print(json.dumps({"schema": "qedleaf-fidelity/1", "status": "passed", "rescored": str(path),
                          "summary": doc["summary"], "reports": reports}, indent=2))
        return 0
    if not (args.source and args.policy):
        print(json.dumps({"schema": "qedleaf-fidelity/1", "status": "inconclusive",
                          "reason": "fidelity-bench needs --source and --policy, or --rescore <fidelity.json>"}, indent=2))
        return 2
    policy, limits, files, output, kw = _fidelity_setup(args)
    targets = args.targets or policy["targets"]
    result = fidelity.run_benchmark(files, targets, max_positions=args.max_positions, budget=args.budget,
                                    timeout=max(limits["wall_seconds"], 1800), **kw)
    if result["status"] != "passed":
        print(json.dumps({"schema": "qedleaf-fidelity/1", "status": result["status"], "reason": result.get("reason"),
                          "detail": result.get("detail")}, indent=2))
        return 2
    summary = fidelity.score(result["rows"])
    doc = {"schema": "qedleaf-fidelity/1", "status": "passed", "lean": result.get("version"), "summary": summary,
           "rows": result["rows"], "note": "advisory; measures the checkers, never a release decision"}
    reports = _write_fidelity_reports(Path(args.report_dir).resolve() if args.report_dir else output / "fidelity", doc)
    print(json.dumps({"schema": "qedleaf-fidelity/1", "status": "passed", "summary": summary, "reports": reports}, indent=2))
    return 0


def register(sub: argparse._SubParsersAction) -> None:
    eq = sub.add_parser("equiv", help="relate candidate statements to gold statements (identical / definitional / "
                                      "equivalent / stronger / weaker / unknown; advisory)")
    eq.add_argument("--source", required=True)
    eq.add_argument("--policy", required=True)
    eq.add_argument("--pair", action="append", required=True, metavar="CANDIDATE=GOLD",
                    help="two declarations of the snapshot (repeatable)")
    eq.add_argument("--budget", type=int, default=200, help="heartbeats per proof attempt, in thousands")
    eq.add_argument("--output", default=".qed-leaf")
    eq.add_argument("--no-cache", action="store_true")
    eq.set_defaults(func=equiv)

    fb = sub.add_parser("fidelity-bench", help="mistranslation benchmark: mutate the targets' statements and measure "
                                               "how often each checker catches each kind of change (advisory)")
    fb.add_argument("--source")
    fb.add_argument("--policy")
    fb.add_argument("--rescore", metavar="FIDELITY_JSON",
                    help="recompute the statistics of an earlier run from its stored rows (no Lean); rewrites "
                         "fidelity.json / fidelity.md / fidelity-tables.tex next to it, or in --report-dir")
    fb.add_argument("--targets", nargs="+", help="proved theorems to mutate (default: the policy's targets)")
    fb.add_argument("--max-positions", type=int, default=2, help="positions per operator and target")
    fb.add_argument("--budget", type=int, default=200, help="heartbeats per proof attempt, in thousands")
    fb.add_argument("--output", default=".qed-leaf")
    fb.add_argument("--report-dir", help="where to write fidelity.json / fidelity.md / fidelity-tables.tex "
                                         "(default <output>/fidelity)")
    fb.add_argument("--no-cache", action="store_true")
    fb.set_defaults(func=fidelity_bench)

    mt = sub.add_parser("mutate", help="semantic mutation testing of a target's definitions (advisory)")
    mt.add_argument("--source", required=True)
    mt.add_argument("--policy", required=True)
    mt.add_argument("--output", default=".qed-leaf")
    mt.add_argument("--targets", nargs="+")
    mt.add_argument("--definitions", nargs="+")
    mt.add_argument("--max-positions", type=int, default=2)
    mt.add_argument("--no-cache", action="store_true")
    mt.set_defaults(func=mutate)

    a = sub.add_parser("advise", help="advisory lints / STALE check for a candidate (never a release decision)")
    a.add_argument("--profile", required=True)
    a.add_argument("--export", help="a candidate export to lint")
    a.add_argument("--certificate", help="a certificate to check staleness against")
    a.add_argument("--candidate", help="candidate dir (for STALE)")
    a.add_argument("--protected-spec", help="protected spec dir (for STALE)")
    a.set_defaults(func=advise)
    m = sub.add_parser("mutate-preview", help="show mutation operators applicable to a source file (advisory)")
    m.add_argument("--source", required=True)
    m.set_defaults(func=mutate_preview)
