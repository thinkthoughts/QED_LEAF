"""Gate sub-commands: profile pinning, manifest verification, sandbox probing.

`verify` runs the full pipeline (M2).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from ..sandbox import landlock
from . import manifest as manifest_mod
from . import profile as profile_mod
from .hashing import digest_file, digest_tree


def _env_with_tools(args: argparse.Namespace) -> dict:
    env = dict(os.environ)
    if getattr(args, "tools_dir", None):
        env["QEDLEAF_TOOLS_DIR"] = str(Path(args.tools_dir).resolve())
    if getattr(args, "toolchain_root", None):
        env["QEDLEAF_TOOLCHAIN_ROOT"] = str(Path(args.toolchain_root).resolve())
    return env


def profile_pin(args: argparse.Namespace) -> int:
    """Fill in binary digests, the protected-spec digest and probed capabilities, then pin."""
    draft = json.loads(Path(args.draft).read_text(encoding="utf-8"))
    draft.pop("digest", None)
    env = _env_with_tools(args)
    root, problem = manifest_mod.resolve_toolchain_root(profile_mod.Profile({**draft, "digest": ""}), env) \
        if "toolchain" in draft else (None, "draft has no toolchain")
    if problem:
        print(json.dumps({"status": "error", "reason": problem}), file=sys.stderr)
        return 2
    bins = draft.setdefault("binaries", {})
    # lean, lake, leanchecker, plus every checker/exporter the draft declares bundled with the toolchain
    toolchain_bins = profile_mod.toolchain_binaries(draft)
    for name, exe in toolchain_bins.items():
        path = manifest_mod._executable(Path(root, "bin", exe))
        if path is not None:
            bins[name] = {**bins.get(name, {}), "sha256": digest_file(path), "source": "toolchain", "executable": exe}
        elif name not in manifest_mod.TOOLCHAIN_BINARIES and not args.allow_missing:
            print(json.dumps({"status": "error", "reason": f"{name}: {exe} is not bundled with {draft['toolchain']['name']}; "
                                                           "pass --allow-missing to keep the draft digest"}), file=sys.stderr)
            return 2
    for name in list(bins):
        if name in toolchain_bins:
            continue
        path = manifest_mod.resolve_tool(name, env)
        if path:
            bins[name]["sha256"] = digest_file(Path(path))
        elif not args.allow_missing:
            print(json.dumps({"status": "error", "reason": f"cannot resolve {name}; pass --allow-missing to keep the draft digest"}),
                  file=sys.stderr)
            return 2
    if args.spec_dir:
        digest, files = digest_tree(Path(args.spec_dir))
        draft.setdefault("protected", {})["digest"] = digest
        draft["protected"]["files"] = files
    bin_dir = Path(root, "bin")
    tool_env = {**env, "PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}", "ELAN_TOOLCHAIN": draft["toolchain"]["name"]}
    draft["capabilities"] = manifest_mod.probe_lake_capabilities(str(bin_dir / "lake"), tool_env)
    try:
        pinned = profile_mod.pin(draft)
    except profile_mod.ProfileError as error:
        print(json.dumps({"status": "error", "reason": str(error)}), file=sys.stderr)
        return 2
    out = Path(args.out)
    if out.exists() and not args.force:
        existing = json.loads(out.read_text(encoding="utf-8"))
        if existing.get("digest") != pinned["digest"]:
            print(json.dumps({"status": "error", "reason": f"{out} exists with a different digest; profiles are never edited in place — bump version and use a new path, or --force"}),
                  file=sys.stderr)
            return 2
    out.write_text(profile_mod.dump(pinned), encoding="utf-8")
    print(json.dumps({"status": "pinned", "id": pinned["id"], "version": pinned["version"], "digest": pinned["digest"], "path": str(out)}))
    return 0


def profile_show(args: argparse.Namespace) -> int:
    try:
        prof = profile_mod.load(Path(args.profile))
    except profile_mod.ProfileError as error:
        print(json.dumps({"status": "invalid", "reason": str(error)}), file=sys.stderr)
        return 2
    print(json.dumps({"status": "valid", "id": prof.id, "version": prof.doc["version"], "digest": prof.digest,
                      "required_checkers": prof.required_checkers, "targets": prof.target_names,
                      "assurance_level": prof.doc["assurance_level"]}, indent=2))
    return 0


def manifest_verify(args: argparse.Namespace) -> int:
    try:
        prof = profile_mod.load(Path(args.profile))
        if args.index:
            profile_mod.verify_against_index(prof, Path(args.index))
    except profile_mod.ProfileError as error:
        print(json.dumps({"status": "inconclusive", "reason": str(error)}), file=sys.stderr)
        return 2
    man = manifest_mod.build(prof, _env_with_tools(args))
    doc = man.to_json()
    doc["status"] = "ok" if man.ok else "inconclusive"
    print(json.dumps(doc, indent=2))
    return 0 if man.ok else 2


def sandbox_probe(args: argparse.Namespace) -> int:
    print(json.dumps(landlock.probe(), indent=2, sort_keys=True))
    return 0


def index_update(args: argparse.Namespace) -> int:
    """Record a pinned profile's digest in the protected index (a governance action)."""
    prof = profile_mod.load(Path(args.profile))
    path = Path(args.index)
    index = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"schema": "qedleaf-protected-index/1", "profiles": {}}
    index["profiles"][prof.id] = {"digest": prof.digest, "version": prof.doc["version"], "path": os.path.relpath(args.profile, path.parent)}
    path.write_text(json.dumps(index, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({"status": "indexed", "id": prof.id, "digest": prof.digest}))
    return 0


def verify(args: argparse.Namespace) -> int:
    from .pipeline import GateRun
    protected = Path(args.protected).resolve()
    profile_path = Path(args.profile)
    if not profile_path.exists():
        # allow --profile <id>: look it up in the protected index
        index = json.loads((protected / "index.json").read_text(encoding="utf-8"))
        entry = index.get("profiles", {}).get(args.profile)
        if not entry:
            print(json.dumps({"status": "inconclusive", "reason": f"unknown profile {args.profile}"}), file=sys.stderr)
            return 2
        profile_path = protected / entry["path"]
    run = GateRun(profile_path, protected, Path(args.candidate), Path(args.output), _env_with_tools(args),
                  backend=getattr(args, "backend", None))
    summary = run.execute()
    print(json.dumps(summary))
    return {"passed": 0, "failed": 1, "inconclusive": 2}[summary["status"]]


def load_shard(path: Path) -> tuple[str, list[str]]:
    """A shard file: the Gate's own `qedleaf-replay-NNN.json` (`{"modules": [...]}`) or a plain JSON list of module
    names. The shard's name is the file stem's last `-` part (`qedleaf-replay-055.json` -> `055`)."""
    doc = json.loads(path.read_text(encoding="utf-8"))
    modules = doc.get("modules") if isinstance(doc, dict) else doc
    if not isinstance(modules, list) or not modules or not all(isinstance(m, str) and m for m in modules):
        raise ValueError(f"{path}: expected a JSON list of module names, or an object with a non-empty 'modules' list")
    stem = path.stem
    return (stem.rsplit("-", 1)[-1] if "-" in stem else stem), modules


def replay_shards(args: argparse.Namespace) -> int:
    """Replay the given module lists one process at a time, each with --memory-mb, on the Gate's own build of the
    candidate; a record (replay-shards.json, evidence.json, step logs), not a verdict. Exit 0 when every shard was
    replayed and accepted, else 2."""
    from .pipeline import GateRun
    protected = Path(args.protected).resolve()
    profile_path = Path(args.profile)
    if not profile_path.exists():
        index = json.loads((protected / "index.json").read_text(encoding="utf-8"))
        entry = index.get("profiles", {}).get(args.profile)
        if not entry:
            print(json.dumps({"status": "inconclusive", "reason": f"unknown profile {args.profile}"}), file=sys.stderr)
            return 2
        profile_path = protected / entry["path"]
    shards: list[tuple[str, list[str]]] = []
    for raw in args.shards:
        try:
            name, modules = load_shard(Path(raw))
        except (OSError, ValueError) as error:
            print(json.dumps({"status": "inconclusive", "reason": str(error)}), file=sys.stderr)
            return 2
        if any(n == name for n, _ in shards):
            name = f"{name}-{len(shards)}"
        shards.append((name, modules))
    run = GateRun(profile_path, protected, Path(args.candidate), Path(args.output), _env_with_tools(args))
    run.replay_shards = shards
    run.replay_memory_mb = args.memory_mb
    run.replay_level = args.import_level
    summary = run.execute()
    print(json.dumps(summary))
    done = summary.get("shards", [])
    return 0 if summary.get("status") == "replay-shards" and done and all(s["state"] == "accepted" for s in done) else 2


def cert_keygen(args: argparse.Namespace) -> int:
    import os
    from . import ed25519
    seed = os.urandom(32).hex()
    pub = ed25519.public_key(bytes.fromhex(seed)).hex()
    Path(args.out).write_text(seed + "\n", encoding="utf-8")
    Path(args.out).chmod(0o600)
    (Path(args.out).with_suffix(".pub")).write_text(pub + "\n", encoding="utf-8")
    print(json.dumps({"status": "generated", "private_key": str(args.out), "public_key": pub}))
    return 0


def cert_verify(args: argparse.Namespace) -> int:
    from . import certificate as cert_mod
    pub = None
    if args.public_key:
        pub = Path(args.public_key).read_text(encoding="utf-8").strip() if Path(args.public_key).is_file() else args.public_key
    result = cert_mod.verify_file(Path(args.certificate), pub)
    print(json.dumps(result, indent=2))
    return 0 if result["ok"] else 2


def register(sub: argparse._SubParsersAction) -> None:
    c = sub.add_parser("cert", help="certificate signing and verification")
    cs = c.add_subparsers(dest="cert_command", required=True)
    kg = cs.add_parser("keygen", help="generate an Ed25519 signing key")
    kg.add_argument("--out", required=True)
    kg.set_defaults(func=cert_keygen)
    cv = cs.add_parser("verify", help="re-verify a stored certificate (integrity + signature + subjects)")
    cv.add_argument("certificate")
    cv.add_argument("--public-key")
    cv.set_defaults(func=cert_verify)

    v = sub.add_parser("verify", help="run the Verify Gate on a candidate under a pinned profile")
    v.add_argument("--profile", required=True, help="profile id (looked up in <protected>/index.json) or path")
    v.add_argument("--protected", required=True, help="protected store root (index.json, profiles/, specs/)")
    v.add_argument("--candidate", required=True, help="candidate source directory")
    v.add_argument("--output", default=".qed-leaf")
    v.add_argument("--tools-dir")
    v.add_argument("--toolchain-root")
    v.add_argument("--backend", choices=["auto", "standalone", "lake-paranoid"], default="auto")
    v.set_defaults(func=verify)

    rs = sub.add_parser("replay-shards", help="build the candidate as the Gate does, then replay the given module lists "
                                             "one process at a time with --memory-mb each; a record, not a verdict")
    rs.add_argument("--profile", required=True, help="profile id (looked up in <protected>/index.json) or path")
    rs.add_argument("--protected", required=True)
    rs.add_argument("--candidate", required=True)
    rs.add_argument("--output", default=".qed-leaf")
    rs.add_argument("--tools-dir")
    rs.add_argument("--toolchain-root")
    rs.add_argument("--shards", nargs="+", required=True, metavar="FILE",
                    help="module lists: the Gate's qedleaf-replay-NNN.json files, or JSON lists of module names")
    rs.add_argument("--memory-mb", type=int, default=None, help="Lean -M for each replay process (default: the profile's limit)")
    rs.add_argument("--import-level", choices=["private", "exported"], default="private",
                    help="the view of each module's imports the kernel replays against: private (default; every body "
                         "visible, as leanchecker) or exported (what the compiler saw for a `module` file: definitions "
                         "not marked @[expose] are opaque)")
    rs.set_defaults(func=replay_shards)

    p = sub.add_parser("profile", help="assurance profile tools")
    ps = p.add_subparsers(dest="profile_command", required=True)
    pin = ps.add_parser("pin", help="digest binaries and the protected spec, probe Lake, and pin a draft profile")
    pin.add_argument("draft")
    pin.add_argument("--out", required=True)
    pin.add_argument("--spec-dir", help="protected specification tree to digest")
    pin.add_argument("--tools-dir")
    pin.add_argument("--toolchain-root")
    pin.add_argument("--allow-missing", action="store_true", help="keep draft digests for unresolved tools")
    pin.add_argument("--force", action="store_true")
    pin.set_defaults(func=profile_pin)
    show = ps.add_parser("show", help="validate and summarise a pinned profile")
    show.add_argument("profile")
    show.set_defaults(func=profile_show)

    m = sub.add_parser("manifest", help="tool manifest verification")
    ms = m.add_subparsers(dest="manifest_command", required=True)
    mverify = ms.add_parser("verify", help="resolve and hash every pinned tool; nonzero exit on any problem")
    mverify.add_argument("--profile", required=True)
    mverify.add_argument("--index", help="protected index.json to verify the profile digest against")
    mverify.add_argument("--tools-dir")
    mverify.add_argument("--toolchain-root")
    mverify.set_defaults(func=manifest_verify)

    s = sub.add_parser("sandbox", help="sandbox capability")
    ss = s.add_subparsers(dest="sandbox_command", required=True)
    probe = ss.add_parser("probe", help="report the Landlock capability of this host")
    probe.set_defaults(func=sandbox_probe)

    i = sub.add_parser("index", help="protected index")
    isub = i.add_subparsers(dest="index_command", required=True)
    upd = isub.add_parser("update", help="record a pinned profile digest in protected/index.json")
    upd.add_argument("--profile", required=True)
    upd.add_argument("--index", required=True)
    upd.set_defaults(func=index_update)
