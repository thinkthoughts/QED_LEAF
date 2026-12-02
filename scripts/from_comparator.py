#!/usr/bin/env python3
"""Turn a Lake project set up for Lean's comparator into a QED_LEAF Gate run.

Such a project ships a `comparator.json` naming the challenge module (statements with `sorry`), the solution
module, the theorem names and the permitted axioms. This script reads that file and the project's Lake
configuration at a pinned commit, and writes, under `--out`:

    protected/specs/<spec>/   the trusted workspace: a derived lakefile.toml (every dependency a `path`
                              require), a `path` lake-manifest.json, the project's lean-toolchain and the
                              challenge module, copied unchanged
    protected/<id>.draft.json the profile draft: the toolchain family's kernels draft with this project's
                              targets, candidate layout (the solution module plus `source_roots`), dependency
                              packages pinned by the Gate's own olean-tree digest, and the limits given here
    candidate/                the project's .lean sources, the challenge module excluded

Nothing of the project is written into the QED_LEAF repository. The Gate then runs on the result:

    python -m qed_leaf profile pin <out>/protected/<id>.draft.json --out <out>/protected/profiles/<id>.v1.json \
        --spec-dir <out>/protected/specs/<spec> --tools-dir "$QEDLEAF_TOOLS_DIR"
    python -m qed_leaf index update --profile <out>/protected/profiles/<id>.v1.json --index <out>/protected/index.json
    python -m qed_leaf verify --profile <id> --protected <out>/protected --candidate <out>/candidate --output <out>/runs

Every dependency must have a build tree (`.lake/packages/<name>/.lake/build/lib/lean`): fetch Mathlib's
cache and `lake build` any package that has none (e.g. `lake build Cli`) before running this. The project's
own build tree must not exist: the Gate builds the candidate from source.

The profile names each package relative to `$QEDLEAF_DEPS_DIR`: the project's `.lake/packages` when pinning,
or a copy of it in node-local memory when the Gate runs on a cluster (`scripts/hpc/gate.sbatch`). Every `lean`
process opens thousands of the packages' compiled files, and a network filesystem makes them wait. The copy
must hash to the same pinned digests.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from qed_leaf.gate import profile as profile_mod  # noqa: E402
from qed_leaf.gate.hashing import digest_tree, is_dependency_artifact  # noqa: E402

STANDARD_AXIOMS = {"propext", "Quot.sound", "Classical.choice"}
BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")
# Lake configuration that is the project's build *infrastructure*, never part of the trusted workspace
DROPPED_KEYS = {"srcDir", "platformIndependent", "lean_exe", "cache", "defaultTargets"}
ZERO = "0" * 64


# ---- a TOML emitter for the subset Lake configurations use ------------------------------------------------
def _scalar(v) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, list):
        return "[" + ", ".join(_scalar(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{k} = {_scalar(x)}" for k, x in _flatten(v)) + "}"
    raise ValueError(f"unsupported TOML value {v!r}")


def _flatten(d: dict, prefix: str = "") -> list[tuple[str, object]]:
    """Nested tables back to dotted keys: Lake spells option names `pp.unicode.fun`, which TOML parses as tables."""
    out = []
    for k, v in d.items():
        if not BARE_KEY.fullmatch(k):
            raise ValueError(f"key {k!r} needs quoting; not supported")
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.extend(_flatten(v, key + "."))
        else:
            out.append((key, v))
    return out


def emit_lakefile(cfg: dict, header: str) -> str:
    lines = [header.rstrip(), ""]
    for k, v in cfg.items():
        if not isinstance(v, (dict, list)) or (isinstance(v, list) and not any(isinstance(x, dict) for x in v)):
            lines.append(f"{k} = {_scalar(v)}")
    for k, v in cfg.items():
        if isinstance(v, dict):
            lines += ["", f"[{k}]"] + [f"{dk} = {_scalar(dv)}" for dk, dv in _flatten(v)]
    for k, v in cfg.items():
        if isinstance(v, list) and any(isinstance(x, dict) for x in v):
            for item in v:
                lines += ["", f"[[{k}]]"] + [f"{ik} = {_scalar(iv)}" for ik, iv in item.items()]
    return "\n".join(lines) + "\n"


# ---- the pieces ------------------------------------------------------------------------------------------
IMPORT_HEAD = re.compile(r"(?:(?:public|private|meta)\s+)*import\b")
IMPORT_NAME = re.compile(r"import\s+(?:all\s+)?([^\s]+)")


def header_imports(path: Path) -> list[str]:
    """The modules a Lean file's header imports (`import M`, `public import M`, `import all M`, several on a line),
    up to its first command; comments, `module` and `prelude` are skipped."""
    names, depth = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if depth:
            depth = max(0, depth + text.count("/-") - text.count("-/"))
            continue
        if not text or text.startswith("--") or text in ("module", "prelude"):
            continue
        if text.startswith("/-"):
            depth = max(0, text.count("/-") - text.count("-/"))
            continue
        if not IMPORT_HEAD.match(text):
            break
        names += IMPORT_NAME.findall(text)
    return names


def challenge_locals(src: Path, challenge_file: Path) -> list[str]:
    """The project's own modules the challenge imports, transitively, in import order. They state what the targets
    mean (the GRH editions' `Challenge` imports `Statements`, which defines `RiemannZetaZerosOnLine` and the rest), so
    they belong to the trusted specification: the protected spec carries them, and a candidate may not."""
    seen, order, queue = set(), [], header_imports(challenge_file)
    while queue:
        mod = queue.pop(0)
        if mod in seen:
            continue
        seen.add(mod)
        path = src / (mod.replace(".", "/") + ".lean")
        if path.is_file():
            order.append(mod)
            queue += header_imports(path)
    return order


def module_source(project: Path, cfg: dict, module: str) -> Path:
    """Where Lake finds a top-level module: in the source directory of the `lean_lib` whose roots name it (a
    library's roots default to its name), the package's `srcDir` joined with the library's own. The Riemann
    Hypothesis development keeps `Challenge.lean` in `src/` with everything else; the GRH editions keep it at the
    project root, through `srcDir = ".."` on the `Challenge` library."""
    pkg_src = project / cfg.get("srcDir", ".")
    for lib in cfg.get("lean_lib", []):
        if module in lib.get("roots", [lib["name"]]):
            return Path(os.path.normpath(pkg_src / lib.get("srcDir", "."))) / f"{module}.lean"
    return pkg_src / f"{module}.lean"


def trusted_lakefile(project_cfg: dict, packages: list[dict], flatten: set[str] = frozenset()) -> dict:
    """The project's configuration as a Gate input: build infrastructure dropped, every require a path into
    `.lake/packages` (the Gate links the pinned, digest-verified trees there), the source tree at the root. The
    libraries in ``flatten`` lose their own `srcDir` (their module is laid at the root with the rest); any other
    library with one is refused, as the Gate's layout could not honour it."""
    cfg = {k: v for k, v in project_cfg.items() if k not in DROPPED_KEYS}
    libs = []
    for lib in project_cfg.get("lean_lib", []):
        lib = dict(lib)
        if "srcDir" in lib:
            if lib["name"] not in flatten:
                raise SystemExit(f"lean_lib {lib['name']} has a srcDir of its own ({lib['srcDir']!r}); the Gate lays "
                                 f"every source at the workspace root")
            del lib["srcDir"]
        libs.append(lib)
    if libs:
        cfg["lean_lib"] = libs
    names = {p["name"] for p in packages}
    requires = []
    for req in project_cfg.get("require", []):
        if req["name"] not in names:
            raise SystemExit(f"require {req['name']} is not in lake-manifest.json")
        requires.append({"name": req["name"], "path": f".lake/packages/{req['name']}"})
    cfg["require"] = requires
    return cfg


def path_manifest(manifest: dict) -> dict:
    pkgs = [{"type": "path", "scope": p.get("scope", ""), "name": p["name"], "manifestFile": p.get("manifestFile", "lake-manifest.json"),
             "inherited": p.get("inherited", False), "dir": f".lake/packages/{p['name']}", "configFile": p.get("configFile", "lakefile.lean")}
            for p in manifest["packages"]]
    return {"version": manifest["version"], "packagesDir": ".lake/packages", "packages": pkgs, "name": manifest["name"],
            "lakeDir": manifest.get("lakeDir", ".lake"), "fixedToolchain": False}


def top_level_names(src: Path) -> list[str]:
    names = set()
    for p in src.iterdir():
        if p.is_dir() and any(p.rglob("*.lean")):
            names.add(p.name)
        elif p.is_file() and p.suffix == ".lean":
            names.add(p.stem)
    return sorted(names)


def _io(p: Path) -> str:
    """Windows refuses paths over 260 characters without the extended-length prefix, and deep developments
    exceed it; elsewhere the path is used as is."""
    s = os.path.abspath(p)
    return "\\\\?\\" + s if os.name == "nt" and not s.startswith("\\\\?\\") else s


def copy_candidate(src: Path, dst: Path, excluded_tops: set[str]) -> tuple[int, int]:
    count = size = 0
    for path in sorted(src.rglob("*.lean")):
        rel = path.relative_to(src)
        if rel.parts[0].removesuffix(".lean") in excluded_tops:
            continue
        target = dst / rel
        os.makedirs(_io(target.parent), exist_ok=True)
        shutil.copyfile(_io(path), _io(target))
        count += 1
        size += os.stat(_io(path)).st_size
    return count, size


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True, help="the Lake project (a clean checkout with its dependencies fetched)")
    ap.add_argument("--commit", required=True, help="the commit the checkout must be at")
    ap.add_argument("--out", required=True, help="output directory (must not exist)")
    ap.add_argument("--id", help="profile id (default: lean-<toolchain>-<spec>)")
    ap.add_argument("--spec", default="project", help="protected spec name")
    ap.add_argument("--base", default="kernels", help="the toolchain family's draft to start from (kernels, standalone, ...)")
    ap.add_argument("--keep-ind-models", action="store_true", help="keep the ind-models row (needs it provisioned)")
    ap.add_argument("--wall-seconds", type=int, default=172800, help="per Gate step (default 48 h)")
    ap.add_argument("--memory-mb", type=int, default=65536, help="per process (default 64 GiB)")
    ap.add_argument("--output-gib", type=int, default=64, help="largest output of one step, e.g. the export (default 64 GiB)")
    ap.add_argument("--replay-jobs", type=int, default=0,
                    help="replay the closure module by module in this many processes (leanchecker mode per-module) instead "
                         "of `leanchecker --fresh` in one, and run the whole-closure kernel rows (`--fresh`) last, alone. "
                         "For developments whose closure does not fit one process (the Riemann Hypothesis one did not "
                         "fit 1.1 TB). 0 keeps the draft's replay")
    ap.add_argument("--replay-memory-mb", type=int, default=0,
                    help="with --replay-jobs: the memory limit (lean -M, MiB) of each replay process, below the profile's "
                         "per-process limit so that a module whose check runs away fails fast (0: the profile's limit)")
    ap.add_argument("--replay-fallback", choices=("none", "exported"), default="none",
                    help="with --replay-jobs: replay a module the kernel gave up on against the private view of its "
                         "imports once more against the exported view, the one its compiler checked it against; the "
                         "evidence records which modules were judged in which view")
    ap.add_argument("--drop", default="", help="comma-separated checker rows to leave out of the profile (e.g. lean4lean,"
                                               "leanchecker-paranoid: advisory kernels that cannot finish at some sizes)")
    args = ap.parse_args()

    project = Path(args.project).resolve()
    out = Path(args.out).resolve()
    if out.exists():
        raise SystemExit(f"{out} exists; choose a new --out")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=project, capture_output=True, text=True, check=True).stdout.strip()
    if head != args.commit:
        raise SystemExit(f"{project} is at {head}, not {args.commit}")
    dirty = subprocess.run(["git", "status", "--porcelain"], cwd=project, capture_output=True, text=True, check=True).stdout.strip()
    if dirty:
        raise SystemExit(f"{project} has local changes:\n{dirty[:800]}")

    comp = json.loads((project / "comparator.json").read_text(encoding="utf-8"))
    cfg = tomllib.loads((project / "lakefile.toml").read_text(encoding="utf-8"))
    manifest = json.loads((project / "lake-manifest.json").read_text(encoding="utf-8"))
    toolchain = (project / "lean-toolchain").read_text(encoding="utf-8").strip()
    tag = toolchain.removeprefix("leanprover/lean4:v")
    src = project / cfg.get("srcDir", ".")
    challenge, solution = comp["challenge_module"], comp["solution_module"]
    if not set(comp["permitted_axioms"]) <= STANDARD_AXIOMS:
        raise SystemExit(f"comparator.json permits non-standard axioms {sorted(set(comp['permitted_axioms']) - STANDARD_AXIOMS)}")
    module_files = {mod: module_source(project, cfg, mod) for mod in (challenge, solution)}
    for mod, path in module_files.items():
        if "." in mod or not path.is_file():
            raise SystemExit(f"module {mod} must be a top-level module ({path} not found)")
    if module_files[solution].parent.resolve() != src.resolve():
        raise SystemExit(f"the solution {solution} must be a top-level file of {src}, where the candidate is taken from")
    if (project / ".lake" / "build").exists():
        raise SystemExit(f"{project}/.lake/build exists: the project's own build output must not be present (the Gate builds from source)")

    # dependencies: every manifest package, pinned by the Gate's digest of its olean tree
    packages = []
    for p in manifest["packages"]:
        pdir = project / ".lake" / "packages" / p["name"]
        lib = pdir / ".lake" / "build" / "lib" / "lean"
        if not lib.is_dir():
            raise SystemExit(f"{p['name']} has no build tree ({lib}); run `lake build {p['name']}` in the project first")
        digest, files = digest_tree(lib, include=is_dependency_artifact)
        print(f"  pinned {p['name']:18s} {len(files):6d} files  {digest[:16]}", flush=True)
        packages.append({"name": p["name"], "url": p.get("url", ""), "rev": p.get("rev", ""),
                         # relative: resolved against $QEDLEAF_DEPS_DIR, the project's .lake/packages or a copy
                         # of it in node-local memory (on a network filesystem every `lean` process waits on it)
                         "package_dir": p["name"], "olean_digest": digest})

    # the trusted workspace
    spec_dir = out / "protected" / "specs" / args.spec
    spec_dir.mkdir(parents=True)
    (out / "protected" / "profiles").mkdir()          # where `profile pin --out` writes the pinned profile
    challenge_libs = {lib["name"] for lib in cfg.get("lean_lib", []) if challenge in lib.get("roots", [lib["name"]])}
    trusted = trusted_lakefile(cfg, manifest["packages"], flatten=challenge_libs)
    text = emit_lakefile(trusted, f"# Trusted workspace for {project.name} @ {head}, derived by scripts/from_comparator.py:\n"
                                  f"# the project's lakefile.toml without its build infrastructure ({', '.join(sorted(DROPPED_KEYS))}),\n"
                                  f"# every require a path into .lake/packages, where the Gate links the pinned trees.")
    if tomllib.loads(text) != trusted:
        raise SystemExit("internal error: the emitted lakefile does not round-trip")
    (spec_dir / "lakefile.toml").write_text(text, encoding="utf-8")
    (spec_dir / "lake-manifest.json").write_text(json.dumps(path_manifest(manifest), indent=1) + "\n", encoding="utf-8")
    (spec_dir / "lean-toolchain").write_text(toolchain + "\n", encoding="utf-8")
    shutil.copyfile(module_files[challenge], spec_dir / f"{challenge}.lean")
    # the challenge's own imports from the project are specification too (see challenge_locals)
    locals_ = challenge_locals(src, module_files[challenge])
    for mod in locals_:
        if "." in mod:
            raise SystemExit(f"the challenge imports {mod}, a module inside a tree of the project; the Gate protects "
                             f"top-level modules only")
        if mod == solution:
            raise SystemExit(f"the challenge imports the solution {solution}")
        shutil.copyfile(src / f"{mod}.lean", spec_dir / f"{mod}.lean")
    if locals_:
        print(f"  protected with the challenge: {', '.join(locals_)} (the challenge imports them)", flush=True)

    # the candidate
    roots = [n for n in top_level_names(src) if n not in (challenge, solution, *locals_)]
    count, size = copy_candidate(src, out / "candidate", {challenge, *locals_})

    # the profile draft
    base = REPO / "profiles" / "drafts" / f"lean-{tag}-{args.base}.draft.json"
    if not base.is_file():
        raise SystemExit(f"no draft {base.name}: QED_LEAF has no profile family for {toolchain}")
    doc = json.loads(base.read_text(encoding="utf-8"))
    if not args.keep_ind_models:
        doc["checkers"] = [c for c in doc["checkers"] if c["name"] != "ind-models"]
        doc["binaries"].pop("ind-models", None)
    pid = args.id or f"lean-{tag}-{args.spec}"
    doc.update({
        "id": pid, "version": 1,
        "description": f"{project.name} @ {head}: {len(comp['theorem_names'])} targets from its comparator.json, "
                       f"challenge {challenge}, solution {solution} plus source roots {', '.join(roots)}; "
                       f"based on lean-{tag}-{args.base} (generated by scripts/from_comparator.py).",
        "protected": {"spec": args.spec, "modules": [challenge, *locals_], "digest": ZERO},
        "candidate": {"modules": [solution], "source_roots": roots},
        "targets": [{"name": n, "kind": "theorem", "obligations": []} for n in comp["theorem_names"]],
        "permitted_axioms": sorted(comp["permitted_axioms"]),
        "dependencies": {"packages": packages, "mathlib": None},
        "limits": {"wall_seconds": args.wall_seconds, "memory_mb": args.memory_mb, "output_bytes": args.output_gib << 30,
                   "max_files": math.ceil(count * 1.1) + 10, "max_source_bytes": math.ceil(size * 1.25) + (1 << 20)},
    })
    dropped = [name.strip() for name in args.drop.split(",") if name.strip()]
    for name in dropped:
        if not any(c["name"] == name for c in doc["checkers"]):
            raise SystemExit(f"--drop {name}: no such checker row in {base.name}")
        if any(c["name"] == name and c.get("required") for c in doc["checkers"]):
            raise SystemExit(f"--drop {name}: a required row cannot be dropped")
    doc["checkers"] = [c for c in doc["checkers"] if c["name"] not in dropped]
    for name in dropped:
        # a binary no row describes cannot be resolved at pin time (`cannot resolve leanchecker-paranoid`)
        doc["binaries"].pop(name, None)
    if args.replay_jobs:
        for chk in doc["checkers"]:
            if chk["name"] == "leanchecker":
                chk.pop("args", None)
                chk.update({"mode": "per-module", "jobs": args.replay_jobs})
                if args.replay_memory_mb:
                    chk["memory_mb"] = args.replay_memory_mb
                if args.replay_fallback != "none":
                    chk["fallback_level"] = args.replay_fallback
            elif chk.get("role") == "kernel" and "--fresh" in chk.get("args", []):
                chk["solo"] = True
    elif args.replay_memory_mb or args.replay_fallback != "none":
        raise SystemExit("--replay-memory-mb and --replay-fallback need --replay-jobs")
    profile_mod.validate(doc)
    draft = out / "protected" / f"{pid}.draft.json"
    draft.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(json.dumps({"profile_draft": str(draft), "spec_dir": str(spec_dir), "candidate": str(out / "candidate"),
                      "candidate_files": count, "candidate_bytes": size, "source_roots": roots,
                      "targets": comp["theorem_names"], "dependencies": [p["name"] for p in packages]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
