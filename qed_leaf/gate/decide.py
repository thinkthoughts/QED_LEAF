"""Python *pre-check* of the release decision.

The authoritative decision is ``Policy.decide`` in the Lean package
(``policy/``), invoked through the pinned ``qedleaf-policy`` executable. This
module exists only so the Gate can stop early and label evidence while it is
being assembled. Invariant (tested in ``tests/test_gate_m2.py``): the pre-check
is never more permissive than Lean — ``precheck(...) == "passed"`` implies
the Lean decision on the same Evidence is ``passed``. The certificate's
outcome field always comes from the Lean executable.
"""
from __future__ import annotations

from ..model import pattern_matches
from .contract import AUTHORITATIVE_CHECKERS
from .profile import Profile

ENVIRONMENT_FLAGS = ("toolchain_matches", "sandbox_ok", "protected_digest_matches", "candidate_pins_match",
                     "export_well_formed")


def _cell(ev: dict, checker: str, target: str) -> str:
    for c in ev.get("matrix", []):
        if c.get("checker") == checker and c.get("target") == target:
            return c.get("state", "not-run")
    return "not-run"


def axiom_permitted(profile_doc: dict, target: str, axiom: str) -> bool:
    """Exactly ``QEDLeaf.axiomPermitted``: by name, or by a pattern scoped to this target."""
    if axiom in profile_doc["permitted_axioms"]:
        return True
    return any(pattern_matches(target, e["pattern"], axiom) for e in profile_doc.get("permitted_axiom_patterns", []))


def explain(profile_doc: dict, ev: dict) -> dict:
    """Return {"outcome": ..., "reasons": [...]} for an Evidence JSON document."""
    reasons: list[str] = []
    targets = [t["name"] for t in profile_doc["targets"]]
    required = [c["name"] for c in profile_doc["checkers"] if c["required"]]
    permitted_exec = set(profile_doc["permitted_execution_boundaries"])

    if ev.get("schema") != "qedleaf-evidence/1":
        return {"outcome": "inconclusive", "reasons": ["evidence schema unknown"]}
    if ev.get("profile", {}).get("id") != profile_doc["id"] or ev.get("profile", {}).get("digest") != profile_doc.get("digest"):
        return {"outcome": "inconclusive", "reasons": ["evidence was produced for a different profile"]}

    env_ok = all(ev.get(flag) is True for flag in ENVIRONMENT_FLAGS)
    for flag in ENVIRONMENT_FLAGS:
        if ev.get(flag) is not True:
            reasons.append(f"{flag} is not established")

    present = set(ev.get("targets_present", []))
    missing = [t for t in targets if t not in present]
    for t in missing:
        reasons.append(f"target {t} is absent from the candidate export")

    rejected_authoritative = False
    incomplete = False
    disagreement = bool(ev.get("disagreement"))
    for d in ev.get("disagreements", []) or []:
        # recorded by the pipeline: a kernel row (required or advisory) rejecting what the Lean kernel accepted, or
        # the export-side and Lean-side ledgers disagreeing; the Lean policy reads the flag, this names the cause
        who = d.get("checker") or d.get("kind") or "a checker"
        reasons.append(f"{who} disagreed on {d.get('target')}: {d.get('diagnostic') or d.get('kind') or 'recorded disagreement'}")
    for t in targets:
        for c in required:
            state = _cell(ev, c, t)
            if state == "accepted":
                continue
            if state == "rejected":
                if c in AUTHORITATIVE_CHECKERS:
                    rejected_authoritative = True
                    reasons.append(f"{c} rejected {t}")
                else:
                    disagreement = True
                    reasons.append(f"{c} rejected {t} while the kernel path accepted it (disagreement)")
            else:
                incomplete = True
                reasons.append(f"{c} on {t}: {state}")

    ledger_violation = False
    ledgers = ev.get("ledgers", {})
    for t in targets:
        entry = ledgers.get(t)
        if entry is None:
            incomplete = True
            reasons.append(f"no trust ledger for {t}")
            continue
        bad_ax = sorted(a for a in entry.get("logical", []) if not axiom_permitted(profile_doc, t, a))
        bad_ex = sorted(set(entry.get("execution", [])) - permitted_exec)
        if bad_ax:
            ledger_violation = True
            reasons.append(f"{t} uses non-permitted axioms {bad_ax}")
        if bad_ex:
            ledger_violation = True
            reasons.append(f"{t} crosses non-permitted execution boundaries {bad_ex}")

    obligations_ok = True
    obligations_missing = False
    expected = {(t["name"], o) for t in profile_doc["targets"] for o in t.get("obligations", [])}
    recorded = {(o["target"], o["obligation"]): o for o in ev.get("obligations", [])}
    for key in sorted(expected):
        row = recorded.get(key)
        if row is None:
            obligations_missing = True
            reasons.append(f"obligation {key[1]} of {key[0]} was not evaluated")
        elif row.get("satisfied") is not True:
            obligations_ok = False
            reasons.append(f"obligation {key[1]} of {key[0]} is not satisfied: {row.get('detail', '')}")

    if env_ok and not missing and not rejected_authoritative and not incomplete and not ledger_violation \
            and obligations_ok and not obligations_missing and not disagreement:
        return {"outcome": "passed", "reasons": []}
    # `failed` is only trustworthy when the environment preconditions held and
    # the rejection is explicit and authoritative.
    if env_ok and (rejected_authoritative or ledger_violation or (missing and _cell(ev, "lean-build", targets[0]) == "accepted")
                   or (not obligations_ok and not incomplete and not obligations_missing)):
        return {"outcome": "failed", "reasons": reasons}
    return {"outcome": "inconclusive", "reasons": reasons}


def precheck(profile: Profile, ev: dict) -> str:
    return explain(profile.doc, ev)["outcome"]
