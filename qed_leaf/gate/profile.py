"""Assurance profiles: versioned, digested, protected documents.

A profile is the *only* place the Gate takes configuration from. It pins the
toolchain, the exporter, every checker and its exit-code contract, binary
digests, the sandbox requirement, the dependency set (with the digest of
every pinned olean tree), both permitted lists, target-scoped axiom patterns
with the trust they declare, the targets with their obligations, resource
limits and signing rules.

Profiles are never edited in place: ``pin`` writes a new document whose
``digest`` field is the SHA-256 of the canonical document without that field.
``load`` refuses a document whose digest does not verify, and the Gate
additionally checks the digest against the protected ``index.json``.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .hashing import canonical, digest_json

SCHEMA = "qedleaf-profile/1"
STANDARD_AXIOMS = ("propext", "Quot.sound", "Classical.choice")
NEVER_PERMITTED_AXIOMS = ("sorryAx",)
OBLIGATIONS = ("nonvacuous", "complexity", "refinement", "runtime")
ASSURANCE_LEVELS = ("advisory", "standard", "high")
CHECKER_KINDS = ("toolchain", "standalone", "lake", "internal")
CHECKER_ROLES = ("checker", "kernel")
REPLAY_MODES = ("fresh", "per-module")
# the view of a module's imports the per-module replay may fall back to (qed_leaf/Replay.lean): `exported` is the one
# the compiler checked a module-system file against; the primary view, every imported body visible, is `leanchecker`'s
REPLAY_FALLBACK_LEVELS = ("exported",)
STATES_IN_TABLE = ("accepted", "rejected", "unsupported", "crash")
SANDBOX_MECHANISMS = ("landlock", "windows-job")
# the binaries every profile pins from the toolchain; `kind: toolchain` checkers and exporters add to them
BASE_TOOLCHAIN_BINARIES = ("lean", "lake", "leanchecker")
# `kind: toolchain` checkers that are pipeline steps run through lake, not binaries of their own
TOOLCHAIN_STEPS = ("lean-build", "leanchecker")
from ..model import NAME  # one definition of a valid Lean declaration name, shared with the analyzer
SHA256 = re.compile(r"[a-f0-9]{64}")
from .workspace import MODULE_COMPONENT  # noqa: E402  (one spelling of a module-name path component)
SOURCE_ROOT = re.compile(MODULE_COMPONENT)


def toolchain_binaries(doc: dict) -> dict[str, str]:
    """Binary name -> executable in the pinned toolchain's ``bin``: ``lean``, ``lake`` and ``leanchecker`` always,
    plus every checker and the exporter the profile declares as ``kind: toolchain`` (Lean 4.35 bundles
    ``leanexport``, ``leanchecker-paranoid``, ``con-leche``, ``con-ron``, ``nanoda_bin`` and ``lean4lean``). A
    checker's key is its name and its value the executable (``nanoda`` -> ``nanoda_bin``); the exporter is keyed by
    its executable, as the pipeline looks it up."""
    names = {n: n for n in BASE_TOOLCHAIN_BINARIES}
    exp = doc.get("exporter")
    if isinstance(exp, dict) and exp.get("kind") == "toolchain" and isinstance(exp.get("executable"), str):
        names[exp["executable"]] = exp["executable"]
    for chk in doc.get("checkers") or []:
        if isinstance(chk, dict) and chk.get("kind") == "toolchain" and chk.get("name") not in TOOLCHAIN_STEPS:
            names[chk["name"]] = chk.get("executable") or chk["name"]
    return names


class ProfileError(ValueError):
    pass


def compute_digest(doc: dict) -> str:
    body = {k: v for k, v in doc.items() if k != "digest"}
    return digest_json(body)


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise ProfileError(message)


def _is_str_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) and v for v in value) and len(set(value)) == len(value)


def validate_axiom_patterns(patterns: object) -> None:
    _require(isinstance(patterns, list), "permitted_axiom_patterns must be a list")
    for entry in patterns:
        _require(isinstance(entry, dict) and set(entry) == {"pattern", "trust"}, "each axiom pattern needs pattern and trust")
        pat, trust = entry["pattern"], entry["trust"]
        _require(isinstance(pat, str) and pat.startswith("{target}.") and len(pat) > len("{target}.")
                 and not any(ch.isspace() for ch in pat) and pat.count("*") <= 1 and (pat.count("*") == 0 or pat.endswith("*")),
                 "axiom patterns must be target-scoped: '{target}.<suffix>' with at most one trailing '*'")
        _require(isinstance(trust, str) and trust.strip(), "each axiom pattern must state the trust it declares")


def validate(doc: dict) -> None:
    _require(isinstance(doc, dict), "profile must be a JSON object")
    _require(doc.get("schema") == SCHEMA, f"profile schema must be {SCHEMA}")
    _require(isinstance(doc.get("id"), str) and re.fullmatch(r"[a-z0-9][a-z0-9.-]{2,63}", doc["id"]), "invalid profile id")
    _require(isinstance(doc.get("version"), int) and doc["version"] >= 1, "profile version must be a positive integer")
    _require(doc.get("assurance_level") in ASSURANCE_LEVELS, f"assurance_level must be one of {ASSURANCE_LEVELS}")

    tc = doc.get("toolchain")
    _require(isinstance(tc, dict) and all(isinstance(tc.get(k), str) and tc[k] for k in
             ("name", "lean_version", "lean_githash", "lake_version")), "toolchain needs name, lean_version, lean_githash, lake_version")
    _require(tc["name"].endswith(":v" + tc["lean_version"]), "toolchain name and lean_version disagree")

    plat = doc.get("platform")
    _require(isinstance(plat, dict) and isinstance(plat.get("os"), str) and isinstance(plat.get("arch"), str), "platform needs os and arch")

    exp = doc.get("exporter")
    _require(isinstance(exp, dict) and isinstance(exp.get("executable"), str) and exp["executable"]
             and exp.get("kind") in ("toolchain", "standalone") and isinstance(exp.get("format_version"), str),
             "exporter needs executable, kind (toolchain|standalone), format_version")

    bins = doc.get("binaries")
    _require(isinstance(bins, dict) and bins, "binaries must be a nonempty object")
    for name, entry in bins.items():
        _require(isinstance(entry, dict) and SHA256.fullmatch(str(entry.get("sha256", ""))), f"binary {name} needs a sha256")

    checkers = doc.get("checkers")
    _require(isinstance(checkers, list) and checkers, "checkers must be a nonempty list")
    names = set()
    for chk in checkers:
        _require(isinstance(chk, dict) and isinstance(chk.get("name"), str) and chk["name"], "checker needs a name")
        _require(chk["name"] not in names, f"duplicate checker {chk['name']}")
        names.add(chk["name"])
        _require(isinstance(chk.get("required"), bool), f"checker {chk['name']} needs boolean required")
        _require(chk.get("kind") in CHECKER_KINDS, f"checker {chk['name']} kind must be one of {CHECKER_KINDS}")
        _require(chk.get("role", "checker") in CHECKER_ROLES, f"checker {chk['name']} role must be one of {CHECKER_ROLES}")
        _require("args" not in chk or _is_str_list(chk["args"]) or chk["args"] == [], f"checker {chk['name']} args must be strings")
        _require("executable" not in chk or (isinstance(chk["executable"], str) and chk["executable"]),
                 f"checker {chk['name']} executable must be a name")
        table = chk.get("exit_codes")
        _require(isinstance(table, dict) and table, f"checker {chk['name']} needs a pinned exit_codes table")
        for code, state in table.items():
            _require(re.fullmatch(r"\d+", code) and state in STATES_IN_TABLE,
                     f"checker {chk['name']}: exit_codes maps decimal codes to {STATES_IN_TABLE}")
        _require(table.get("0") == "accepted", f"checker {chk['name']}: exit 0 must map to accepted")
        _require(all(state != "accepted" for code, state in table.items() if code != "0"),
                 f"checker {chk['name']}: only exit 0 may map to accepted")
        if chk["kind"] == "standalone":
            _require(chk["name"] in bins, f"standalone checker {chk['name']} needs a pinned binary digest")
        if chk["kind"] == "toolchain" and chk["name"] not in TOOLCHAIN_STEPS:
            _require(chk["name"] in bins, f"toolchain checker {chk['name']} needs the pinned digest of its bundled binary")
        _require(chk.get("role") != "kernel" or chk["kind"] in ("standalone", "toolchain"),
                 f"kernel {chk['name']} must be a standalone or toolchain-bundled binary")
        # the replay's shape: `leanchecker` alone takes a mode (`fresh`: the toolchain binary over the whole closure in
        # one process; `per-module`: Lean's kernel replay module by module in `jobs` processes, qed_leaf/Replay.lean)
        _require("mode" not in chk or (chk["name"] == "leanchecker" and chk["mode"] in REPLAY_MODES),
                 f"checker {chk['name']}: mode is a leanchecker setting, one of {REPLAY_MODES}")
        _require("jobs" not in chk or (chk["name"] == "leanchecker" and isinstance(chk["jobs"], int)
                                       and not isinstance(chk["jobs"], bool) and 1 <= chk["jobs"] <= 4096),
                 f"checker {chk['name']}: jobs is the leanchecker replay's process count, 1..4096")
        # the per-module replay's own memory limit (`lean -M`, MiB, per process) and the view of a module's imports it
        # may fall back to for a module whose check exceeds that limit against the private view (pipeline._run_replay)
        per_module = chk["name"] == "leanchecker" and chk.get("mode") == "per-module"
        _require("memory_mb" not in chk or (per_module and isinstance(chk["memory_mb"], int)
                                            and not isinstance(chk["memory_mb"], bool) and 1024 <= chk["memory_mb"] <= 16777216),
                 f"checker {chk['name']}: memory_mb is the per-module replay's per-process limit in MiB, 1024..16777216")
        _require("fallback_level" not in chk or (per_module and chk["fallback_level"] in REPLAY_FALLBACK_LEVELS),
                 f"checker {chk['name']}: fallback_level is a per-module replay setting, one of {REPLAY_FALLBACK_LEVELS}")
        # `solo`: a kernel row that runs after every other checker, alone (it needs the node to itself)
        _require("solo" not in chk or (isinstance(chk["solo"], bool) and chk.get("role") == "kernel"),
                 f"checker {chk['name']}: solo is a boolean for kernel rows")
    _require("lean-build" in names, "profile must include the lean-build checker")
    if exp["kind"] == "toolchain":
        _require(exp["executable"] in bins, f"toolchain exporter {exp['executable']} needs the pinned digest of its bundled binary")
    _require("comparator" not in names, "the comparator checker was retired; use statement-match / definition-hole / protected-audit")

    sb = doc.get("sandbox")
    _require(isinstance(sb, dict) and isinstance(sb.get("required"), bool) and sb.get("mechanism") in SANDBOX_MECHANISMS
             and isinstance(sb.get("min_abi"), int) and sb.get("network") in ("deny", "unrestricted"),
             f"sandbox needs required, mechanism in {SANDBOX_MECHANISMS}, min_abi, network in deny|unrestricted")
    _require(sb["required"] or doc["assurance_level"] == "advisory",
             "a profile without a required sandbox can only be advisory")
    _require(sb["network"] == "deny" or doc["assurance_level"] == "advisory",
             "a sandbox that cannot deny the network can only back an advisory profile")
    _require(sb["mechanism"] == "landlock" or doc["assurance_level"] == "advisory",
             f"sandbox mechanism {sb['mechanism']} isolates less than Landlock and can only back an advisory profile")

    deps = doc.get("dependencies")
    _require(isinstance(deps, dict) and isinstance(deps.get("packages"), list), "dependencies.packages must be a list")
    seen_deps = set()
    for pkg in deps["packages"]:
        _require(isinstance(pkg, dict) and all(isinstance(pkg.get(k), str) for k in ("name", "url", "rev")),
                 "each dependency needs name, url, rev")
        _require(pkg["name"] not in seen_deps, f"duplicate dependency {pkg['name']}")
        seen_deps.add(pkg["name"])
        has_root = "package_dir" in pkg or "olean_root" in pkg
        _require(not has_root or SHA256.fullmatch(str(pkg.get("olean_digest", ""))),
                 f"dependency {pkg['name']}: a pinned olean tree needs olean_digest (sha256 of its .olean/.ilean files)")
        _require(not ("olean_digest" in pkg) or has_root, f"dependency {pkg['name']}: olean_digest needs package_dir or olean_root")
        for key in ("package_dir", "olean_root"):
            _require(key not in pkg or (isinstance(pkg[key], str) and pkg[key]), f"dependency {pkg['name']}: {key} must be a path")

    axioms = doc.get("permitted_axioms")
    _require(_is_str_list(axioms) or axioms == [], "permitted_axioms must be a list of unique names")
    for never in NEVER_PERMITTED_AXIOMS:
        _require(never not in axioms, f"{never} may never be permitted")
    validate_axiom_patterns(doc.get("permitted_axiom_patterns", []))
    _require(_is_str_list(doc.get("permitted_execution_boundaries")) or doc.get("permitted_execution_boundaries") == [],
             "permitted_execution_boundaries must be a list")

    prot = doc.get("protected")
    _require(isinstance(prot, dict) and _is_str_list(prot.get("modules")) and prot["modules"]
             and SHA256.fullmatch(str(prot.get("digest", ""))),
             "protected needs modules and the digest of the protected specification tree")
    _require(isinstance(prot.get("strict_closure", False), bool), "protected.strict_closure must be a bool")
    cand = doc.get("candidate")
    _require(isinstance(cand, dict) and _is_str_list(cand.get("modules")) and cand["modules"], "candidate needs modules")
    _require(not set(prot["modules"]) & set(cand["modules"]), "protected and candidate modules must be disjoint")
    # source_roots: top-level module trees (`Development/…`) whose files belong to the candidate without a root file
    # of their own. They are built only as far as `candidate.modules` import them, and they are candidate code
    # everywhere the Gate asks "is this the candidate's?" (the initializer scan included).
    roots = cand.get("source_roots", [])
    _require(roots == [] or (_is_str_list(roots) and all(SOURCE_ROOT.fullmatch(r) for r in roots)),
             "candidate.source_roots must be distinct top-level module names")
    reserved = set(cand["modules"]) | {m.split(".")[0] for m in prot["modules"]}
    _require(not set(roots) & reserved, "candidate.source_roots must be disjoint from the candidate and protected modules")

    targets = doc.get("targets")
    _require(isinstance(targets, list) and targets, "targets must be nonempty")
    seen = set()
    for t in targets:
        _require(isinstance(t, dict) and isinstance(t.get("name"), str) and NAME.fullmatch(t["name"]), "target needs a valid name")
        _require(t["name"] not in seen, f"duplicate target {t['name']}")
        seen.add(t["name"])
        _require(t.get("kind") in ("theorem", "definition"), f"target {t['name']} kind must be theorem|definition")
        _require(isinstance(t.get("hole", False), bool) and (t["kind"] == "definition" or not t.get("hole", False)),
                 f"target {t['name']}: hole applies to definitions only")
        obligations = t.get("obligations", [])
        _require(isinstance(obligations, list) and all(o in OBLIGATIONS for o in obligations),
                 f"target {t['name']} obligations must be among {OBLIGATIONS}")
        if "nonvacuous" in obligations:
            _require(isinstance(t.get("witness"), str) and t["witness"], f"target {t['name']} needs a witness theorem")
        if "complexity" in obligations:
            _require(isinstance(t.get("bound_theorem"), str), f"target {t['name']} needs bound_theorem")
        if "refinement" in obligations:
            _require(isinstance(t.get("relation_theorem"), str), f"target {t['name']} needs relation_theorem")
    for t in targets:
        for key in ("witness", "bound_theorem", "relation_theorem"):
            if t.get(key):
                _require(t[key] in seen, f"{key} {t[key]} of {t['name']} must itself be a target")

    limits = doc.get("limits")
    _require(isinstance(limits, dict) and all(isinstance(limits.get(k), int) and limits[k] > 0 for k in
             ("wall_seconds", "memory_mb", "output_bytes", "max_files", "max_source_bytes")),
             "limits need wall_seconds, memory_mb, output_bytes, max_files, max_source_bytes")
    _require(isinstance(limits.get("retries_on_starved_timeout", 1), int) and limits.get("retries_on_starved_timeout", 1) >= 0,
             "limits.retries_on_starved_timeout must be a non-negative integer")

    sign = doc.get("signing")
    _require(isinstance(sign, dict) and isinstance(sign.get("required"), bool) and sign.get("algorithm") in ("ed25519",),
             "signing needs required and algorithm=ed25519")
    if doc["assurance_level"] == "high":
        _require(sign["required"], "high assurance requires signing")
    if sign["required"]:
        _require(isinstance(sign.get("public_key"), str) and sign["public_key"], "signing.required needs public_key")

    caps = doc.get("capabilities")
    _require(isinstance(caps, dict) and all(isinstance(caps.get(k), bool) for k in
             ("lake_check", "lake_comparator", "lake_paranoid")), "capabilities need probed lake_check/lake_comparator/lake_paranoid")

    if "digest" in doc:
        _require(doc["digest"] == compute_digest(doc), "profile digest does not verify")


@dataclass(frozen=True)
class Profile:
    doc: dict

    @property
    def id(self) -> str:
        return self.doc["id"]

    @property
    def digest(self) -> str:
        return self.doc["digest"]

    @property
    def toolchain(self) -> dict:
        return self.doc["toolchain"]

    def checker(self, name: str) -> dict | None:
        for chk in self.doc["checkers"]:
            if chk["name"] == name:
                return chk
        return None

    @property
    def required_checkers(self) -> list[str]:
        return [c["name"] for c in self.doc["checkers"] if c["required"]]

    @property
    def targets(self) -> list[dict]:
        return self.doc["targets"]

    @property
    def target_names(self) -> list[str]:
        return [t["name"] for t in self.doc["targets"]]

    def exit_table(self, checker: str) -> dict[str, str] | None:
        chk = self.checker(checker)
        return None if chk is None else chk["exit_codes"]


def pin(doc: dict) -> dict:
    """Return a copy with a fresh, verified digest."""
    doc = copy.deepcopy(doc)
    doc.pop("digest", None)
    validate(doc)
    doc["digest"] = compute_digest(doc)
    return doc


def load(path: Path) -> Profile:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProfileError(f"cannot read profile {path}: {error}") from error
    validate(doc)
    _require("digest" in doc, "profile is not pinned (no digest)")
    return Profile(doc)


def dump(doc: dict) -> str:
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def verify_against_index(profile: Profile, index_path: Path) -> None:
    """The protected index maps profile ids to the digest that is in force."""
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ProfileError(f"cannot read protected index {index_path}: {error}") from error
    _require(index.get("schema") == "qedleaf-protected-index/1", "unknown protected index schema")
    entry = index.get("profiles", {}).get(profile.id)
    _require(isinstance(entry, dict) and entry.get("digest") == profile.digest,
             f"profile {profile.id} digest {profile.digest[:12]} is not the one recorded in the protected index")


__all__ = ["BASE_TOOLCHAIN_BINARIES", "Profile", "ProfileError", "SCHEMA", "STANDARD_AXIOMS", "canonical", "compute_digest",
           "dump", "load", "pin", "toolchain_binaries", "validate", "validate_axiom_patterns", "verify_against_index"]
