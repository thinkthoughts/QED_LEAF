"""Statement fidelity (advisory): equivalence checking and a mistranslation benchmark.

``Fidelity.lean`` does the logic in Lean; this module runs it and scores the result.

* ``check_equivalence`` relates a candidate statement to a gold statement: ``identical``,
  ``definitional``, ``equivalent`` (both implications proved with logic-level steps), ``stronger``,
  ``weaker`` or ``unknown``. It replaces exact matching where a correct formalisation may be worded
  differently.
* ``run_benchmark`` derives meaning-changing *mutants* and meaning-preserving *controls* from proved
  target theorems and runs every checker on each; ``score`` turns the rows into detection and
  false-alarm rates per checker and per operator.

Ground truth (see ``Fidelity.lean``): controls are equivalent by construction; a mutant is a
*verified* mistranslation when Lean refutes it (the gold statement is a theorem, so a false variant
cannot be equivalent). Mutants that automation proves true, or cannot decide, still change the claim
and are counted in the *by-construction* rates, which are reported separately.

Everything here is evidence for a reviewer, never a Gate verdict.
"""
from __future__ import annotations

import math
import random
from collections import Counter
from pathlib import Path

from ..model import digest
from ..worker import DEFAULT_HEARTBEATS, DEFAULT_MEMORY_MB, TOOLCHAIN, adapter_digest, driver_file, prepare_workspace, run_driver

MARKER = "QED_LEAF_FIDELITY"
ADAPTER = "QEDLeafAdapterFidelity"

# checker name -> (description, alarm predicate on a row)
CHECKERS = {
    "structural": ("statement is not alpha-equivalent to the gold statement (exact match)",
                   lambda r: r.get("structural") != "identical"),
    "definitional": ("statement is not definitionally equal to the gold statement (isDefEq)",
                     lambda r: r.get("definitional") != "defeq"),
    "equivalence": ("no logic-level proof of equivalence in both directions",
                    lambda r: r.get("equivalence") != "equivalent"),
    "vacuity": ("the statement's hypotheses are contradictory",
                lambda r: r.get("vacuity") == "contradictory"),
}


def driver_source(modules: list[str]) -> str:
    # synchronous elaboration: every proof attempt must report its verdict before the next starts
    return driver_file(ADAPTER, "qed_leaf_fidelity", modules, prelude="set_option Elab.async false in\n")


def _run(files: dict[str, str], args: dict, *, timeout: float, memory_mb: int, toolchain: str,
         dependencies: list[dict] | tuple, cache_dir: Path | None, jobs: int, run_root: Path | None) -> dict:
    ws = prepare_workspace(files, timeout, memory_mb, DEFAULT_HEARTBEATS, toolchain, dependencies, cache_dir, jobs, run_root)
    base = {"logs": ws.logs, "cache": {k: v for k, v in ws.cache.items() if k != "dir"}}
    if ws.failure:
        return {**ws.failure, **base}
    key = digest({"driver": adapter_digest(ADAPTER), "modules": sorted(ws.module_keys.items()), "args": args})
    result = run_driver(ws, "QEDLeafFidelity", driver_source(sorted(ws.modules)), MARKER, timeout, memory_mb,
                        DEFAULT_HEARTBEATS, cache_key=key, adapter=ADAPTER, args=args)
    base["cache"] = {k: v for k, v in ws.cache.items() if k != "dir"}
    if result["status"] != "passed":
        return {**result, **base}
    rows = result["value"]
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        return {"status": "inconclusive", "reason": "fidelity driver produced an unexpected document", **base}
    return {"status": "passed", "rows": rows, "cached": result.get("cached", False), "version": ws.version, **base}


def check_equivalence(files: dict[str, str], pairs: list[tuple[str, str]], *, budget: int = 200, timeout: float = 600,
                      memory_mb: int = DEFAULT_MEMORY_MB, toolchain: str = TOOLCHAIN, dependencies: list[dict] | tuple = (),
                      cache_dir: Path | None = None, jobs: int = 1, run_root: Path | None = None) -> dict:
    """Relate each (candidate, gold) declaration pair of the snapshot."""
    args = {"mode": "equiv", "pairs": [list(p) for p in pairs], "budget": int(budget)}
    return _run(files, args, timeout=timeout, memory_mb=memory_mb, toolchain=toolchain, dependencies=dependencies,
                cache_dir=cache_dir, jobs=jobs, run_root=run_root)


def run_benchmark(files: dict[str, str], targets: list[str], *, max_positions: int = 2, budget: int = 200,
                  timeout: float = 1800, memory_mb: int = DEFAULT_MEMORY_MB, toolchain: str = TOOLCHAIN,
                  dependencies: list[dict] | tuple = (), cache_dir: Path | None = None, jobs: int = 1,
                  run_root: Path | None = None) -> dict:
    """Generate and check the mutants and controls of every target theorem."""
    args = {"mode": "bench", "targets": sorted(targets), "max_positions": int(max_positions), "budget": int(budget)}
    return _run(files, args, timeout=timeout, memory_mb=memory_mb, toolchain=toolchain, dependencies=dependencies,
                cache_dir=cache_dir, jobs=jobs, run_root=run_root)


# --------------------------------------------------------------------------- scoring


def _log_choose(n: int, k: int) -> float:
    return math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)


def _binom_cdf(k: int, n: int, p: float) -> float:
    if k < 0:
        return 0.0
    if k >= n or p <= 0:
        return 1.0
    if p >= 1:
        return 0.0
    return min(1.0, sum(math.exp(_log_choose(n, i) + i * math.log(p) + (n - i) * math.log1p(-p)) for i in range(k + 1)))


def _root(g) -> float:
    lo, hi = 0.0, 1.0
    sign_lo = g(lo) > 0
    for _ in range(200):
        mid = (lo + hi) / 2
        if (g(mid) > 0) == sign_lo:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def clopper_pearson(k: int, n: int, alpha: float = 0.05) -> tuple[float, float] | None:
    """Exact two-sided interval for a binomial proportion."""
    if n == 0:
        return None
    lo = 0.0 if k == 0 else _root(lambda p: 1 - _binom_cdf(k - 1, n, p) - alpha / 2)
    hi = 1.0 if k == n else _root(lambda p: _binom_cdf(k, n, p) - alpha / 2)
    return lo, hi


BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20261013
# A refuted mutant is false and the gold statement is true, so it can be neither alpha-equivalent, definitionally
# equal nor provably equivalent to the gold: these checkers detect every verified mistranslation by soundness, and
# that rate is reported as guaranteed rather than measured.
SOUND_DETECTORS = ("structural", "definitional", "equivalence")


def cluster_bootstrap(clusters: list[tuple[int, int]], resamples: int = BOOTSTRAP_RESAMPLES,
                      seed: int = BOOTSTRAP_SEED, alpha: float = 0.05) -> tuple[float, float] | None:
    """Percentile interval for a pooled rate whose observations come in clusters: the variants of one theorem.

    Each resample draws theorems with replacement and recomputes sum(k)/sum(n) over the drawn theorems, so variants
    of the same theorem are never treated as independent trials (the Clopper--Pearson interval assumes they are).
    Deterministic for a given seed. At the boundary (every theorem at 0, or every theorem at n) the interval
    degenerates to a point; callers then report the theorem-level exact interval instead."""
    clusters = [(k, n) for k, n in clusters if n]
    if not clusters:
        return None
    rng = random.Random(seed)
    m = len(clusters)
    rates = []
    for _ in range(resamples):
        k = n = 0
        for _ in range(m):
            ck, cn = clusters[rng.randrange(m)]
            k += ck
            n += cn
        rates.append(k / n)
    rates.sort()
    return rates[math.floor(alpha / 2 * (resamples - 1))], rates[math.ceil((1 - alpha / 2) * (resamples - 1))]


def _rate(population: list[dict], event, guaranteed: bool = False) -> dict:
    """A rate over benchmark rows with its uncertainty, respecting that rows cluster by theorem.

    ``ci95`` is the interval to report: a theorem-level bootstrap when it is informative, nothing when the rate is
    guaranteed by soundness, and nothing at the boundary, where ``theorems.ci95`` (the exact interval for the share
    of theorems with at least one event) is the honest statement. ``ci95_naive`` is the Clopper--Pearson interval
    that treats variants as independent; it is kept for comparison only."""
    k, n = sum(1 for r in population if event(r)), len(population)
    out = {"k": k, "n": n, "rate": (k / n) if n else None, "guaranteed": guaranteed}
    if not n:
        return {**out, "ci95": None, "ci95_method": None, "ci95_naive": None, "theorems": None}
    by_target: dict[str, list[int]] = {}
    for r in population:
        cell = by_target.setdefault(r.get("target", "?"), [0, 0])
        cell[0] += 1 if event(r) else 0
        cell[1] += 1
    clusters = [(ck, cn) for ck, cn in by_target.values()]
    affected = sum(1 for ck, _ in clusters if ck)
    theorem_ci = clopper_pearson(affected, len(clusters))
    naive = clopper_pearson(k, n)
    boot = cluster_bootstrap(clusters)
    if guaranteed:
        ci, method = None, "guaranteed by soundness"
    elif boot and boot[0] < boot[1]:
        ci, method = boot, (f"theorem-level bootstrap: {BOOTSTRAP_RESAMPLES} resamples of {len(clusters)} theorems, "
                            f"percentile 2.5-97.5, seed {BOOTSTRAP_SEED}")
    else:
        ci, method = None, "at the boundary: see theorems.ci95, the exact interval for the share of theorems with an event"
    rounded = lambda iv: [round(iv[0], 4), round(iv[1], 4)] if iv else None
    return {**out, "ci95": rounded(ci), "ci95_method": method, "ci95_naive": rounded(naive),
            "theorems": {"n": len(clusters), "with_event": affected, "ci95": rounded(theorem_ci)}}


def score(rows: list[dict]) -> dict:
    """Detection and false-alarm rates of every checker, overall and per operator, with abstention and coverage."""
    ok = [r for r in rows if r.get("wellformed")]
    controls = [r for r in ok if r.get("kind") == "control"]
    mutants = [r for r in ok if r.get("kind") == "mutant"]
    refuted = [r for r in mutants if r.get("truth") == "refuted"]
    checkers = {}
    for name, (description, alarm) in CHECKERS.items():
        flagged = [r for r in refuted + controls if alarm(r)]
        checkers[name] = {
            "alarm_when": description,
            "detection_verified": _rate(refuted, alarm, guaranteed=name in SOUND_DETECTORS),
            "detection_by_construction": _rate(mutants, alarm),
            "false_alarms": _rate(controls, alarm),
            "precision_verified": _rate(flagged, lambda r: r.get("truth") == "refuted"),
        }
    decided = lambda r: r.get("truth") in ("refuted", "proved")
    directional = lambda r: r.get("equivalence") in ("stronger", "weaker")
    abstention = {
        "note": ("abstention is an answer of its own: the refutation automation leaves a mutant undetermined, the "
                 "equivalence check answers unknown (no direction), the vacuity probe cannot decide"),
        "ground_truth": {"decided": _rate(mutants, decided),
                         "by_outcome": dict(Counter(r.get("truth") for r in mutants))},
        "equivalence": {"relations_on_controls": dict(Counter(r.get("equivalence") for r in controls)),
                        "relations_on_mutants": dict(Counter(r.get("equivalence") for r in mutants)),
                        "unknown_on_controls": _rate(controls, lambda r: r.get("equivalence") == "unknown"),
                        "direction_on_mutants": _rate(mutants, directional),
                        "direction_on_refuted": _rate(refuted, directional)},
        "vacuity": {"on_controls": dict(Counter(r.get("vacuity") for r in controls)),
                    "on_mutants": dict(Counter(r.get("vacuity") for r in mutants))},
    }
    per_theorem = []
    for target in sorted({r["target"] for r in ok if "target" in r}):
        group = [r for r in ok if r.get("target") == target]
        gc = [r for r in group if r["kind"] == "control"]
        gm = [r for r in group if r["kind"] == "mutant"]
        gr = [r for r in gm if r.get("truth") == "refuted"]
        per_theorem.append({"target": target, "controls": len(gc), "mutants": len(gm), "refuted": len(gr),
                            "false_alarms": {name: sum(1 for r in gc if alarm(r)) for name, (_, alarm) in CHECKERS.items()},
                            "detections_verified": {name: sum(1 for r in gr if alarm(r)) for name, (_, alarm) in CHECKERS.items()}})
    operators = []
    for (label, kind) in sorted({(r["operator"], r["kind"]) for r in ok}, key=lambda x: (x[1] != "mutant", x[0])):
        group = [r for r in ok if r["operator"] == label and r["kind"] == kind]
        row = {"operator": label, "kind": kind, "n": len(group),
               "truth": {t: sum(1 for r in group if r.get("truth") == t) for t in ("refuted", "proved", "undetermined")}
               if kind == "mutant" else None,
               "alarms": {name: sum(1 for r in group if alarm(r)) for name, (_, alarm) in CHECKERS.items()},
               "relations": {rel: sum(1 for r in group if r.get("equivalence") == rel)
                             for rel in ("equivalent", "stronger", "weaker", "unknown")}}
        operators.append(row)
    return {
        "variants": {"total": len(rows), "wellformed": len(ok), "illformed": len(rows) - len(ok),
                     "controls": len(controls), "mutants": len(mutants),
                     "mutants_refuted": len(refuted),
                     "mutants_proved_true": sum(1 for r in mutants if r.get("truth") == "proved"),
                     "mutants_undetermined": sum(1 for r in mutants if r.get("truth") == "undetermined")},
        "targets": sorted({r["target"] for r in rows if "target" in r}),
        "checkers": checkers,
        "operators": operators,
        "abstention": abstention,
        "per_theorem": per_theorem,
        "uncertainty": ("variants of one theorem are not independent trials: ci95 is a theorem-level bootstrap "
                        f"({BOOTSTRAP_RESAMPLES} resamples, seed {BOOTSTRAP_SEED}); rates that soundness guarantees carry "
                        "no interval; at the boundary (no theorem, or every theorem, with an event) theorems.ci95 gives "
                        "the exact interval for the share of theorems affected; ci95_naive (Clopper-Pearson over "
                        "variants) is kept for comparison only"),
        "ground_truth": ("controls are equivalent by construction; a mutant is a verified mistranslation when Lean "
                         "refutes it (kernel-checked negation or a decide-checked counterexample), which is sound because "
                         "the gold statement is a theorem; every mutant changes the claim by construction"),
    }


# --------------------------------------------------------------------------- reports


def _pct(rate: dict) -> str:
    if not rate["n"]:
        return "n/a"
    head = f"{rate['k']}/{rate['n']} ({100 * rate['rate']:.1f}%"
    if rate["guaranteed"]:
        return head + ", guaranteed by soundness)"
    if rate["ci95"]:
        lo, hi = rate["ci95"]
        return head + f", 95% CI {100 * lo:.1f}–{100 * hi:.1f} across theorems)"
    t = rate["theorems"]
    lo, hi = t["ci95"]
    return head + f"; {t['with_event']}/{t['n']} theorems affected, 95% CI {100 * lo:.1f}–{100 * hi:.1f}% of theorems)"


def _counts(counter: dict) -> str:
    return ", ".join(f"{k} {v}" for k, v in sorted(counter.items(), key=lambda kv: (-kv[1], str(kv[0])))) or "none"


def render_markdown(doc: dict) -> str:
    v = doc["variants"]
    lines = [
        "# Statement-fidelity benchmark",
        "",
        f"{len(doc['targets'])} gold theorems, {v['wellformed']} well-formed variants "
        f"({v['mutants']} mutants, {v['controls']} controls; {v['illformed']} ill-typed variants discarded).",
        f"Mutants refuted by Lean (verified mistranslations): {v['mutants_refuted']}; proved true: "
        f"{v['mutants_proved_true']}; undetermined: {v['mutants_undetermined']}.",
        "",
        "## Checkers",
        "",
        "| Checker | Detects verified mistranslations | Detects all mutants | False alarms on rewordings |",
        "|---|---|---|---|",
    ]
    for name, c in doc["checkers"].items():
        lines.append(f"| {name} | {_pct(c['detection_verified'])} | {_pct(c['detection_by_construction'])} | "
                     f"{_pct(c['false_alarms'])} |")
    ab = doc["abstention"]
    eq = ab["equivalence"]
    lines += ["", f"Uncertainty: {doc['uncertainty']}.", "",
              "## Abstention and coverage", "",
              "| Question | Answer |", "|---|---|",
              f"| Ground truth decided (mutant refuted or proved by Lean) | {_pct(ab['ground_truth']['decided'])} |",
              f"| Mutants by ground truth | {_counts(ab['ground_truth']['by_outcome'])} |",
              f"| Equivalence check answers `unknown` on a rewording | {_pct(eq['unknown_on_controls'])} |",
              f"| Equivalence check gives a direction (stronger / weaker) on a mutant | {_pct(eq['direction_on_mutants'])} |",
              f"| Equivalence check gives a direction on a verified mistranslation | {_pct(eq['direction_on_refuted'])} |",
              f"| Relations reported on rewordings | {_counts(eq['relations_on_controls'])} |",
              f"| Relations reported on mutants | {_counts(eq['relations_on_mutants'])} |",
              f"| Vacuity probe on rewordings | {_counts(ab['vacuity']['on_controls'])} |",
              f"| Vacuity probe on mutants | {_counts(ab['vacuity']['on_mutants'])} |",
              "", f"{ab['note']}.", ""]
    lines += ["## Per theorem", "",
              "| Theorem | Controls | Mutants | Refuted | False alarms: structural / definitional / equivalence / vacuity | Verified detections: structural / definitional / equivalence / vacuity |",
              "|---|---|---|---|---|---|"]
    for t in doc["per_theorem"]:
        fa, dv = t["false_alarms"], t["detections_verified"]
        lines.append(f"| {t['target']} | {t['controls']} | {t['mutants']} | {t['refuted']} | "
                     f"{fa['structural']} / {fa['definitional']} / {fa['equivalence']} / {fa['vacuity']} | "
                     f"{dv['structural']} / {dv['definitional']} / {dv['equivalence']} / {dv['vacuity']} |")
    lines += ["", "## Operators", "",
              "| Operator | Kind | n | Refuted / proved / undetermined | Alarms: structural / definitional / equivalence / vacuity | Equivalence relation (eq / stronger / weaker / unknown) |",
              "|---|---|---|---|---|---|"]
    for o in doc["operators"]:
        t = o["truth"]
        truth = f"{t['refuted']} / {t['proved']} / {t['undetermined']}" if t else "equivalent by construction"
        a = o["alarms"]
        rel = o["relations"]
        lines.append(f"| {o['operator']} | {o['kind']} | {o['n']} | {truth} | {a['structural']} / {a['definitional']} / "
                     f"{a['equivalence']} / {a['vacuity']} | {rel['equivalent']} / {rel['stronger']} / {rel['weaker']} / "
                     f"{rel['unknown']} |")
    lines += ["", f"Ground truth: {doc['ground_truth']}.", ""]
    return "\n".join(lines)


def _tex(s: str) -> str:
    out = s.replace("\\", "\\textbackslash{}")
    for a, b in (("&", "\\&"), ("%", "\\%"), ("_", "\\_"), ("#", "\\#"), ("$", "\\$")):
        out = out.replace(a, b)
    for a, b in (("≤", "$\\le$"), ("≥", "$\\ge$"), ("≠", "$\\ne$"), ("¬", "$\\neg$"), ("∧", "$\\wedge$"),
                 ("∨", "$\\vee$"), ("∃", "$\\exists$"), ("∀", "$\\forall$"), ("→", "$\\to$"), ("−", "$-$"),
                 ("<", "$<$"), (">", "$>$")):
        out = out.replace(a, b)
    return out


def _texrate(rate: dict) -> str:
    """``rate & interval`` cells: a theorem-level bootstrap interval, `by soundness', or at the boundary the share
    of theorems affected with its exact interval."""
    if not rate["n"]:
        return "--- & ---"
    head = f"{rate['k']}/{rate['n']} ({100 * rate['rate']:.0f}\\,\\%)"
    if rate["guaranteed"]:
        return head + " & by soundness"
    if rate["ci95"]:
        lo, hi = rate["ci95"]
        return head + f" & [{100 * lo:.0f}, {100 * hi:.0f}]"
    t = rate["theorems"]
    lo, hi = t["ci95"]
    return head + f" & {t['with_event']}/{t['n']} thm.\\ [{100 * lo:.0f}, {100 * hi:.0f}]"


def render_latex_tables(doc: dict) -> str:
    """Three tables (checkers, abstention, operators) for inclusion in a LaTeX document (booktabs)."""
    v = doc["variants"]
    rows = "\n".join(f"{_tex(name)} & {_texrate(c['detection_verified'])} & {_texrate(c['false_alarms'])} \\\\"
                     for name, c in doc["checkers"].items())
    checker_table = (
        "\\begin{table}[!htbp]\\centering\\small\n"
        f"\\caption{{Checkers on {v['wellformed']} statement variants of {len(doc['targets'])} proved theorems: "
        f"{v['mutants_refuted']} verified mistranslations (mutants refuted by Lean) and {v['controls']} meaning-preserving "
        "rewordings. Intervals are 95\\,\\% theorem-level bootstrap intervals (variants of one theorem are not "
        "independent); `by soundness' marks a rate that cannot be otherwise; at the boundary the cell gives the "
        "theorems affected and the exact 95\\,\\% interval for that share.}\n\\label{tab:fidelity-checkers}\n"
        "\\begin{tabular}{@{}lrrrr@{}}\\toprule\n"
        "Checker & \\multicolumn{2}{c}{Detects mistranslations} & \\multicolumn{2}{c}{False alarms on rewordings} \\\\\n"
        "\\cmidrule(lr){2-3}\\cmidrule(l){4-5} & rate & 95\\,\\% interval & rate & 95\\,\\% interval \\\\\\midrule\n"
        f"{rows}\n\\bottomrule\\end{{tabular}}\\end{{table}}\n")
    ab = doc["abstention"]
    eq = ab["equivalence"]
    abstention_table = (
        "\\begin{table}[!htbp]\\centering\\small\n"
        "\\caption{Abstention and coverage. Ground truth: whether Lean refuted or proved a mutant. Equivalence check: "
        "\\emph{unknown} is an abstention; a direction (stronger / weaker) is a decided answer beyond `not equivalent'. "
        "Intervals as in Table~\\ref{tab:fidelity-checkers}.}\n\\label{tab:fidelity-abstention}\n"
        "\\begin{tabular}{@{}lrr@{}}\\toprule\nQuantity & rate & 95\\,\\% interval \\\\\\midrule\n"
        f"ground truth decided (mutant refuted or proved) & {_texrate(ab['ground_truth']['decided'])} \\\\\n"
        f"equivalence check: \\emph{{unknown}} on a rewording & {_texrate(eq['unknown_on_controls'])} \\\\\n"
        f"equivalence check: direction given on a mutant & {_texrate(eq['direction_on_mutants'])} \\\\\n"
        f"equivalence check: direction given on a verified mistranslation & {_texrate(eq['direction_on_refuted'])} \\\\\n"
        "\\bottomrule\\end{tabular}\\end{table}\n")
    op_rows = []
    for o in doc["operators"]:
        t = o["truth"]
        truth = f"{t['refuted']}/{t['proved']}/{t['undetermined']}" if t else "---"
        a = o["alarms"]
        rel = o["relations"]
        op_rows.append(f"{_tex(o['operator'])} & {o['kind']} & {o['n']} & {truth} & {a['structural']} & {a['definitional']} & "
                       f"{a['equivalence']} & {a['vacuity']} & {rel['equivalent']}/{rel['stronger']}/{rel['weaker']}/"
                       f"{rel['unknown']} \\\\")
    operator_table = (
        "\\begin{table}[!htbp]\\centering\\footnotesize\n"
        "\\caption{Variants by operator. \\emph{Truth}: refuted / proved true / undetermined (mutants only). "
        "\\emph{Alarms}: variants each checker flags. \\emph{Relation}: what the equivalence check proved "
        "(equivalent / stronger / weaker / unknown).}\n\\label{tab:fidelity-operators}\n"
        "\\begin{tabular}{@{}llrcrrrrc@{}}\\toprule\n"
        " & & & & \\multicolumn{4}{c}{Alarms} & \\\\\\cmidrule(lr){5-8}\n"
        "Operator & Kind & $n$ & Truth & struct. & defeq & equiv. & vacuity & Relation \\\\\\midrule\n"
        + "\n".join(op_rows) + "\n\\bottomrule\\end{tabular}\\end{table}\n")
    return checker_table + "\n" + abstention_table + "\n" + operator_table
