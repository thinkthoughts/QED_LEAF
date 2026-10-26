"""Analyzer core: one candidate snapshot, one policy, an optional protected specification → a report.

``run_analysis`` is the function behind ``qed-leaf analyze``; ``batch`` and
``redteam`` call it too. It never trusts anything the worker *claims*: every
check is recomputed here from the facts the Lean adapter reported, and the
outcome is ``model.decide`` over the check matrix.

Checkers (a policy lists the ones it requires):

* ``lean-build``, ``target-exists``, ``axiom-policy``, ``sorry-free`` — as before,
  with ``axiom-policy`` now honouring target-scoped axiom *patterns* and
  recording every pattern-permitted axiom as declared trust;
* ``statement-match`` — the candidate's target states exactly the protected
  specification's proposition (canonical structural equality);
* ``definition-hole`` — every protected definition a statement depends on is
  restated identically (or, for a declared hole, with the same kind/type);
* ``protected-audit`` — the protected statements themselves reach no ``sorry``
  or forbidden axiom through their types;
* ``vacuity-probe`` — bounded automation cannot derive ``False`` from a
  target's hypotheses (a success is a kernel-checked proof of vacuity).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .model import axiom_permitted, decide, digest, is_internal_name, policy_limits, validate_policy
from .store import Store
from .worker import DEFAULT_MEMORY_MB, TOOLCHAIN, extract, snapshot

PROTECTED_CHECKERS = ("statement-match", "definition-hole", "protected-audit")


def read_json(path: Path) -> dict:
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Cannot read JSON {path}: {error}") from error
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return value


def load_policy(path: Path) -> dict:
    policy = read_json(path)
    validate_policy(policy)
    return policy


def resolve_dependencies(policy: dict, base: Path) -> list[dict]:
    out = []
    for dep in policy.get("dependencies", []):
        root = Path(dep["root"])
        if not root.is_absolute():
            root = (base / root).resolve()
        out.append({**dep, "root": str(root)})
    return out


def _index(extraction: dict | None) -> dict[str, dict]:
    if not extraction or extraction.get("status") != "passed":
        return {}
    return {f["name"]: f for f in extraction.get("facts", [])}


def _same_declaration(p: dict, c: dict, hole: bool) -> tuple[bool, str]:
    if p["kind"] != c["kind"]:
        return False, f"kind {c['kind']} != protected {p['kind']}"
    if len(p["levels"]) != len(c["levels"]):
        return False, f"universe parameter count {len(c['levels'])} != {len(p['levels'])}"
    if p.get("safety", "safe") != c.get("safety", "safe"):
        return False, f"safety {c.get('safety')} != protected {p.get('safety')}"
    if p["type_canon"] != c["type_canon"]:
        return False, "type differs from the protected specification"
    if not hole and p.get("value_canon") != c.get("value_canon"):
        return False, "definition body differs from the protected specification"
    return True, "hole: kind, type and universes agree" if hole else "identical to the protected specification"


def evaluate_checks(policy: dict, cand: dict, prot: dict | None, protected_given: bool,
                    vacuity: dict | None = None) -> dict:
    targets = policy["targets"]
    required = set(policy["required_checkers"])
    holes = {d["name"]: bool(d.get("hole", False)) for d in policy.get("definitions", [])}
    cand_ok = cand.get("status") == "passed"
    cand_facts = _index(cand)
    prot_ok = prot is not None and prot.get("status") == "passed"
    prot_facts = _index(prot)
    want_protected = protected_given or bool(required & set(PROTECTED_CHECKERS))
    checks: list[dict] = []
    trust: list[dict] = []
    definitions: list[dict] = []

    def add(target: str, check: str, status: str, evidence) -> None:
        checks.append({"target": target, "check": check, "status": status, "evidence": evidence})

    protected_sorry_decls = sorted(n for n, f in prot_facts.items()
                                   if "sorryAx" in f.get("axioms", []) and n not in targets) if prot_ok else []

    for t in targets:
        fact = cand_facts.get(t)
        add(t, "lean-build", "passed" if cand_ok else "inconclusive", "Lean 4 kernel compilation")
        present = fact is not None and fact["kind"] == "theorem"
        add(t, "target-exists", "passed" if present else ("failed" if cand_ok else "inconclusive"),
            "Lean environment declaration table" if present else (f"{t} is not a theorem in the candidate" if cand_ok else "no facts"))
        axioms = sorted(set(fact.get("axioms", []))) if fact else []
        forbidden, scoped = [], []
        for ax in axioms:
            ok, entry = axiom_permitted(policy, t, ax)
            if not ok:
                forbidden.append(ax)
            elif entry is not None:
                row = {"axiom": ax, "pattern": entry["pattern"], "trust": entry["trust"]}
                scoped.append(row)
                trust.append({"target": t, **row})
        add(t, "axiom-policy", "failed" if forbidden else ("passed" if fact else "inconclusive"),
            {"axioms": axioms, "forbidden": forbidden, "pattern_scoped": scoped})
        add(t, "sorry-free", "failed" if "sorryAx" in axioms else ("passed" if fact else "inconclusive"),
            {"axioms": axioms})

        if want_protected:
            if not prot_ok:
                why = (prot or {}).get("reason") if prot else "no protected specification supplied"
                for c in PROTECTED_CHECKERS:
                    add(t, c, "inconclusive", why)
            else:
                pf = prot_facts.get(t)
                # statement-match
                if pf is None or pf["kind"] != "theorem":
                    add(t, "statement-match", "failed", f"{t} is not a theorem of the protected specification")
                elif fact is None:
                    add(t, "statement-match", "failed" if cand_ok else "inconclusive", f"{t} absent from the candidate")
                else:
                    ok, why = _same_declaration(pf, fact, hole=True)
                    add(t, "statement-match", "passed" if ok else "failed",
                        {"detail": why, "protected_type": pf["type"], "candidate_type": fact["type"]})
                # definition-hole: every local declaration the protected statement depends on
                names = sorted((set(pf.get("type_deps", [])) if pf else set()) | set(holes)) if pf else sorted(holes)
                names = [n for n in names if n != t]
                results = []
                for name in names:
                    p, c = prot_facts.get(name), cand_facts.get(name)
                    if p is None:
                        results.append({"name": name, "status": "failed", "detail": "listed in the policy but absent from the protected specification"})
                    elif c is None:
                        results.append({"name": name, "status": "failed" if cand_ok else "inconclusive", "detail": "candidate lacks this protected declaration"})
                    else:
                        ok, why = _same_declaration(p, c, holes.get(name, False))
                        results.append({"name": name, "status": "passed" if ok else "failed", "detail": why, "hole": holes.get(name, False)})
                definitions.extend(r for r in results if r not in definitions)
                add(t, "definition-hole", ("passed" if all(r["status"] == "passed" for r in results) else
                                          ("failed" if any(r["status"] == "failed" for r in results) else "inconclusive")),
                    {"declarations": results} if results else "the protected statement depends on no local declaration")
                # protected-audit: the statement itself must be built on nothing unproved
                if pf is None:
                    add(t, "protected-audit", "failed", f"{t} absent from the protected specification")
                else:
                    type_axioms = sorted(set(pf.get("type_axioms", [])))
                    bad = [ax for ax in type_axioms if not axiom_permitted(policy, t, ax)[0]]
                    add(t, "protected-audit", "failed" if bad else "passed",
                        {"type_axioms": type_axioms, "forbidden": bad, "protected_sorry_declarations": protected_sorry_decls})

        if vacuity is not None or "vacuity-probe" in required:
            probe = (vacuity or {}).get("results", {}).get(t) if vacuity and vacuity.get("status") == "passed" else None
            if probe is None:
                add(t, "vacuity-probe", "inconclusive", (vacuity or {}).get("reason", "probe did not run"))
            else:
                add(t, "vacuity-probe", "failed" if probe.get("contradictory") else "passed", probe)
    return {"checks": checks, "declared_trust": trust, "definitions": definitions,
            "protected_sorry_declarations": protected_sorry_decls}


def _timing(*extractions: dict | None) -> dict:
    steps = []
    for ex in extractions:
        for row in (ex or {}).get("logs", []):
            steps.append({"command": " ".join(Path(c).name if i == 0 else c for i, c in enumerate(row["command"]))[:200],
                          "seconds": row.get("seconds", 0), "cpu_seconds": row.get("cpu_seconds", 0),
                          "reason": row.get("reason"), "timeout_kind": row.get("timeout_kind"), "attempts": row.get("attempts", 1)})
    caches = [ex.get("cache", {}) for ex in extractions if ex]
    return {"build_seconds": round(sum(s["seconds"] for s in steps), 3),
            "cpu_seconds": round(sum(s["cpu_seconds"] for s in steps), 3),
            "steps": steps,
            "cache": {"hits": sum(len(c.get("hits", [])) for c in caches), "misses": sum(len(c.get("misses", [])) for c in caches)},
            "waves": [ex.get("waves", []) for ex in extractions if ex]}


def _metrics(policy: dict, cand: dict) -> dict:
    facts = _index(cand)
    out = {}
    for t in policy["targets"]:
        f = facts.get(t)
        if f:
            out[t] = {"type_size": f.get("type_size"), "proof_size": f.get("value_size"), "axioms": len(f.get("axioms", [])),
                      "module": f.get("module")}
    return out


def inconclusive_report(policy: dict | None, reason: str, output: Path, extra: dict | None = None) -> dict:
    report = {"schema": 2, "created_at": datetime.now(timezone.utc).isoformat(), "analyzer": __version__,
              "status": "inconclusive", "formal_verification": "inconclusive", "mathematical_fidelity": "review-pending",
              "reason": reason, "policy": ({"id": digest(policy), **policy} if policy else None),
              "toolchain": (policy or {}).get("toolchain", TOOLCHAIN), **(extra or {})}
    output.mkdir(parents=True, exist_ok=True)
    report_id = Store(output).put("reports", report)
    return {"status": "inconclusive", "reason": reason, "report": report_id,
            "path": str(output / "reports" / f"{report_id}.json"), "report_doc": report}


def load_policy_for_run(path: Path, all_theorems: bool) -> dict:
    """With ``all_theorems`` the policy may leave ``targets`` empty: they are filled from the snapshot's own
    theorems after extraction. Every other field is validated up front exactly as usual."""
    if not all_theorems:
        return load_policy(path)
    policy = read_json(path)
    policy["targets"] = list(policy.get("targets") or [])
    validate_policy({**policy, "targets": policy["targets"] or ["qedleaf_all_theorems_placeholder"]})
    return policy


def theorem_names(extraction: dict, files: dict[str, str]) -> list[str]:
    """User-written theorems declared in the snapshot's own modules, read from the Lean adapter's facts."""
    modules = {path[:-len(".lean")].replace("/", ".") for path in files}
    return sorted(f["name"] for f in extraction.get("facts", [])
                  if f["kind"] == "theorem" and f["module"] in modules and not is_internal_name(f["name"]))


def lean_messages_of_interest(extraction: dict) -> list[dict]:
    """Lean's own errors, and its `declaration uses sorry` warnings (the sorry *sites*)."""
    return [m for m in extraction.get("messages", [])
            if m["severity"] == "error" or (m["severity"] == "warning" and "uses 'sorry'" in m["message"].replace("`", "'"))]


def run_analysis(source: Path, policy_path: Path, output: Path, protected: Path | None = None, *,
                 timeout: float | None = None, memory_mb: int | None = None, jobs: int | None = None,
                 cache: bool = True, local_trust: bool = False, include: list[str] | None = None,
                 probe_vacuity: bool = False, all_theorems: bool = False) -> dict:
    """Analyze ``source`` under ``policy_path``; returns the summary dict (with the full ``report_doc`` and the
    snapshot's ``files``, which the diagnostics formatter needs to locate declarations)."""
    source, policy_path, output = Path(source).resolve(), Path(policy_path).resolve(), Path(output).resolve()
    policy = load_policy_for_run(policy_path, all_theorems)
    limits = policy_limits(policy)
    timeout = timeout if timeout is not None else limits["wall_seconds"]
    memory_mb = memory_mb if memory_mb is not None else limits["memory_mb"]
    jobs = jobs if jobs is not None else limits["jobs"]
    include = include or policy.get("include", ["**/*.lean"])
    snap_report: dict = {}
    files = snapshot(source, include=include, limits=limits, report=snap_report)
    source_id = digest(files)
    policy_id = digest(policy)
    if not local_trust:
        return inconclusive_report(policy, "Local trusted-source acknowledgement is required", output, {"source": source_id})
    if policy.get("protected", {}).get("required") and protected is None:
        return inconclusive_report(policy, "the policy requires a protected specification (--protected) and none was supplied",
                                   output, {"source": source_id})
    deps = resolve_dependencies(policy, policy_path.parent)
    cache_dir = output / "cache" if cache else None
    run_root = output / "runs"
    extra = list(policy["targets"]) + [d["name"] for d in policy.get("definitions", [])]
    common = dict(timeout=timeout, memory_mb=memory_mb, toolchain=policy["toolchain"], dependencies=deps,
                  cache_dir=cache_dir, jobs=jobs, run_root=run_root)
    cand = extract(files, extra_names=extra, **common)
    if all_theorems:
        found = theorem_names(cand, files)
        policy["targets"] = sorted(set(policy["targets"]) | set(found))
        if policy["targets"]:
            validate_policy(policy)
        policy_id = digest(policy)
    prot = None
    prot_files = None
    if protected is not None:
        prot_report: dict = {}
        prot_files = snapshot(Path(protected).resolve(), include=include, limits=limits, report=prot_report)
        prot = extract(prot_files, extra_names=extra, **common)
    vac = None
    if probe_vacuity or "vacuity-probe" in policy["required_checkers"]:
        from .probes import vacuity_probe
        vac = vacuity_probe(files, policy["targets"], **common)
    ev = evaluate_checks(policy, cand, prot, protected is not None, vac)
    formal = decide(ev["checks"], policy["required_checkers"], policy["targets"])
    report = {
        "schema": 2, "created_at": datetime.now(timezone.utc).isoformat(), "analyzer": __version__,
        "status": formal, "formal_verification": formal, "mathematical_fidelity": "review-pending",
        "review": {"status": "pending", "how": "qed-leaf review --report <this report> --reviewer <id> --decision match|mismatch",
                   "note": "formal verification never establishes that the statement captures the intended mathematics"},
        "timing": _timing(cand, prot, vac), "metrics": _metrics(policy, cand),
        "source": {"id": source_id, "files": sorted(files), "ignored": snap_report.get("ignored", [])},
        "protected": ({"id": digest(prot_files), "files": sorted(prot_files),
                       "status": prot.get("status"), "reason": prot.get("reason")} if prot_files is not None else None),
        "policy": {"id": policy_id, **policy},
        "toolchain": cand.get("version", policy["toolchain"]), "toolchain_pin": policy["toolchain"],
        "dependencies": cand.get("dependencies", []),
        "facts": cand.get("facts", []),
        "protected_facts": [f for f in (prot or {}).get("facts", []) if f["name"] in extra or f["name"] in
                            {n for r in ev["definitions"] for n in [r["name"]]}],
        "checks": ev["checks"], "declared_trust": ev["declared_trust"], "definitions": ev["definitions"],
        "protected_sorry_declarations": ev["protected_sorry_declarations"],
        "vacuity": vac,
        "lean_messages": lean_messages_of_interest(cand),
        "all_theorems": all_theorems,
        "worker": {"accepted": cand.get("status") == "passed", "status": cand.get("status"), "reason": cand.get("reason"),
                   "detail": cand.get("detail"), "run_dir": cand.get("run_dir")},
    }
    output.mkdir(parents=True, exist_ok=True)
    report_id = Store(output).put("reports", report)
    return {"status": formal, "report": report_id, "path": str(output / "reports" / f"{report_id}.json"),
            "report_doc": report, "files": files}
