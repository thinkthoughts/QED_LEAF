"""Pure, fail-closed acceptance logic; never consumes worker acceptance claims."""
from __future__ import annotations

import hashlib
import json
import re

TOOLCHAIN_RE = re.compile(r"leanprover/lean4:v(\d+\.\d+\.\d+(?:-rc\d+)?)")
DEFAULT_TOOLCHAIN = "leanprover/lean4:v4.33.1"
CHECKERS = ("lean-build", "target-exists", "axiom-policy", "sorry-free", "statement-match", "definition-hole",
            "protected-audit", "vacuity-probe")
POLICY_V1_KEYS = {"schema", "targets", "permitted_axioms", "required_checkers", "track", "toolchain"}
POLICY_V2_OPTIONAL = {"limits", "dependencies", "permitted_axiom_patterns", "protected", "include", "definitions",
                      "mutation_targets", "description"}
LIMIT_KEYS = ("max_files", "max_source_bytes", "memory_mb", "wall_seconds", "jobs")
# A Lean declaration name: dot-separated components, each either «guillemet-escaped» or a run of Unicode word
# characters (letters incl. Greek, digits, subscripts, `_`) plus `'`, `!`, `?`; the first component may not
# start with a digit. Real names such as `card_le_αβ` or `foo₁'` must validate.
NAME = re.compile(r"(?:«[^»\n]+»|(?!\d)[\w'!?]+)(?:\.(?:«[^»\n]+»|[\w'!?]+))*")


AUX_COMPONENT = re.compile(r"^(match_\d+|proof_\d+|eq_\d+|eq_def|eq_unfold)$")


def is_internal_name(name: str) -> bool:
    """Lean-generated auxiliary declarations (`_proof_1`, `_simp_1_1`, `match_1`, equation lemmas, `_private.…`).
    They are checked like everything else — a `sorry` in one shows up in every theorem that uses it — but they
    are not theorems a person wrote, so `--all-theorems` does not make them targets."""
    parts = name.split(".")
    return any(p.startswith("_") for p in parts) or bool(AUX_COMPONENT.match(parts[-1]))


def canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def decide(checks: list[dict], required: list[str], targets: list[str]) -> str:
    if not targets or not required or len(set(targets)) != len(targets):
        return "inconclusive"
    expected = {(target, check) for target in targets for check in required}
    indexed: dict[tuple, list[str]] = {}
    for row in checks:
        key = (row.get("target"), row.get("check"))
        indexed.setdefault(key, []).append(row.get("status"))
    if any("failed" in indexed.get(key, []) for key in expected):
        return "failed"
    if any(indexed.get(key) != ["passed"] for key in expected):
        return "inconclusive"
    return "passed"


def release(formal: str, fidelity: str, track: str) -> bool:
    return formal == "passed" and fidelity == "expert-reviewed-match" and track == "completed-proof"


def pattern_matches(target: str, pattern: str, axiom: str) -> bool:
    """A target-scoped axiom pattern: ``{target}`` is the target's own name; a
    trailing ``*`` matches any suffix. Mirrors ``QEDLeaf.patternMatches`` in the
    Lean policy exactly; never more permissive."""
    if not pattern.startswith("{target}."):
        return False
    concrete = target + pattern[len("{target}"):]
    if concrete.endswith("*"):
        return axiom.startswith(concrete[:-1])
    return axiom == concrete


def axiom_permitted(policy: dict, target: str, axiom: str) -> tuple[bool, dict | None]:
    """(permitted?, the pattern entry that permitted it, or None if by exact name)."""
    if axiom in policy["permitted_axioms"]:
        return True, None
    for entry in policy.get("permitted_axiom_patterns", []):
        if pattern_matches(target, entry["pattern"], axiom):
            return True, entry
    return False, None


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise ValueError(message)


def _str_list(values: object, key: str) -> None:
    _require(isinstance(values, list) and all(isinstance(x, str) and x for x in values)
             and len(set(values)) == len(values), f"Invalid {key}")


def validate_policy(policy: dict) -> None:
    _require(isinstance(policy, dict), "Policy must be a JSON object")
    schema = policy.get("schema")
    if schema == 1:
        _require(set(policy) == POLICY_V1_KEYS, "Policy has missing or unknown fields")
        _require(policy["toolchain"] == DEFAULT_TOOLCHAIN, "Only Lean 4.33.1 is supported by policy schema 1")
    elif schema == 2:
        _require(POLICY_V1_KEYS <= set(policy) and set(policy) <= POLICY_V1_KEYS | POLICY_V2_OPTIONAL,
                 "Policy has missing or unknown fields")
        _require(isinstance(policy["toolchain"], str) and TOOLCHAIN_RE.fullmatch(policy["toolchain"]),
                 "toolchain must be a leanprover/lean4:vX.Y.Z[-rcN] pin")
    else:
        raise ValueError("Unsupported policy schema or track")
    _require(policy["track"] in {"completed-proof", "open-conjecture"}, "Unsupported policy schema or track")
    for key in ("targets", "permitted_axioms", "required_checkers"):
        _str_list(policy[key], key)
    _require(bool(policy["targets"]) and bool(policy["required_checkers"]), "Targets and required checkers must be nonempty")
    _require("sorryAx" not in policy["permitted_axioms"], "sorryAx may not be permitted")
    if schema == 1:
        return
    _require(all(c in CHECKERS for c in policy["required_checkers"]), f"required_checkers must be among {CHECKERS}")
    _require(all(NAME.fullmatch(t) for t in policy["targets"]), "Invalid targets")
    limits = policy.get("limits", {})
    _require(isinstance(limits, dict) and set(limits) <= set(LIMIT_KEYS)
             and all(isinstance(v, int) and v > 0 for v in limits.values()), f"limits may only pin {LIMIT_KEYS}")
    deps = policy.get("dependencies", [])
    _require(isinstance(deps, list), "dependencies must be a list")
    seen = set()
    for dep in deps:
        _require(isinstance(dep, dict) and set(dep) >= {"name", "root", "digest"} and set(dep) <= {"name", "root", "digest", "rev", "url"},
                 "each dependency needs name, root, digest (optionally rev, url)")
        _require(isinstance(dep["name"], str) and dep["name"] and dep["name"] not in seen, "dependency names must be unique")
        seen.add(dep["name"])
        _require(isinstance(dep["root"], str) and dep["root"], f"dependency {dep['name']} needs an olean root")
        _require(isinstance(dep["digest"], str) and re.fullmatch(r"[a-f0-9]{64}", dep["digest"]),
                 f"dependency {dep['name']} needs the sha256 tree digest of its olean root")
    patterns = policy.get("permitted_axiom_patterns", [])
    _require(isinstance(patterns, list), "permitted_axiom_patterns must be a list")
    for entry in patterns:
        _require(isinstance(entry, dict) and set(entry) == {"pattern", "trust"}, "each axiom pattern needs pattern and trust")
        pat, trust = entry["pattern"], entry["trust"]
        _require(isinstance(pat, str) and pat.startswith("{target}.") and len(pat) > len("{target}.")
                 and not any(ch.isspace() for ch in pat) and pat.count("*") <= 1 and (pat.count("*") == 0 or pat.endswith("*")),
                 "axiom patterns must be target-scoped: '{target}.<suffix>' with at most one trailing '*'")
        _require(isinstance(trust, str) and trust.strip(), "each axiom pattern must state the trust it declares")
    prot = policy.get("protected", {})
    _require(isinstance(prot, dict) and set(prot) <= {"required"} and isinstance(prot.get("required", False), bool),
             "protected may only carry required: bool")
    include = policy.get("include", ["**/*.lean"])
    _str_list(include, "include")
    defs = policy.get("definitions", [])
    _require(isinstance(defs, list), "definitions must be a list")
    for d in defs:
        _require(isinstance(d, dict) and set(d) <= {"name", "hole"} and isinstance(d.get("name"), str)
                 and NAME.fullmatch(d["name"]) and isinstance(d.get("hole", False), bool),
                 "each definition needs a name and optionally hole: bool")
    _str_list(policy.get("mutation_targets", []), "mutation_targets")
    if "description" in policy:
        _require(isinstance(policy["description"], str), "description must be a string")
    needs_protected = {"statement-match", "definition-hole", "protected-audit"} & set(policy["required_checkers"])
    if needs_protected:
        _require(prot.get("required", False), f"{sorted(needs_protected)} require protected.required = true")


def policy_limits(policy: dict) -> dict:
    """Effective analyzer limits: policy pins override the defaults."""
    base = {"max_files": 100, "max_source_bytes": 2 * 1024 * 1024, "memory_mb": 4096, "wall_seconds": 300, "jobs": 1}
    base.update(policy.get("limits", {}))
    return base
