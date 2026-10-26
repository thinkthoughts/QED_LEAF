"""VS Code integration: tasks that run QED_LEAF and a problem matcher that turns its findings into
clickable entries in the Problems panel.

``qed-leaf vscode init [project]`` writes, without overwriting anything that exists unless ``--force``:

* ``.vscode/tasks.json`` with three tasks — *verify current file*, *verify project*, *pin dependencies*;
* ``qed-leaf-policy.json``, a local development policy: the project's own ``lean-toolchain``, the three
  standard axioms, the four default checkers, ``targets: []`` (the tasks pass ``--all-theorems``), and every
  build tree Lake has produced (``.lake/packages/*`` and the project's own ``.lake/build``) pinned by digest.

``qed-leaf deps pin`` re-computes those digests after a ``lake build``; until then a run reports
*dependency digest mismatch* instead of silently trusting changed build files.

Everything runs locally; the tasks only invoke the Python interpreter and package that ran ``init``.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

from ..model import DEFAULT_TOOLCHAIN, TOOLCHAIN_RE
from ..worker import dependency_digest

POLICY_FILE = "qed-leaf-policy.json"
STANDARD_AXIOMS = ["propext", "Quot.sound", "Classical.choice"]
CHECKERS = ["lean-build", "target-exists", "axiom-policy", "sorry-free"]
# file:line:col: severity: message — the lazy file group copes with Windows drive letters (C:\...)
PROBLEM_PATTERN = r"^(.+?):(\d+):(\d+):\s+(error|warning|info):\s+(.*)$"


def project_toolchain(project: Path) -> str:
    f = project / "lean-toolchain"
    if f.is_file():
        pin = f.read_text(encoding="utf-8").strip()
        if TOOLCHAIN_RE.fullmatch(pin):
            return pin
    return DEFAULT_TOOLCHAIN


def dependency_entries(project: Path, cache_dir: Path | None) -> list[dict]:
    """Every Lake build tree of the project, pinned by the digest of its loadable build files."""
    roots: list[tuple[str, Path]] = []
    packages = project / ".lake" / "packages"
    if packages.is_dir():
        for pkg in sorted(p for p in packages.iterdir() if p.is_dir()):
            lib = pkg / ".lake" / "build" / "lib" / "lean"
            if lib.is_dir():
                roots.append((pkg.name, lib))
    own = project / ".lake" / "build" / "lib" / "lean"
    if own.is_dir():
        roots.append(("project-build", own))
    out = []
    for name, root in roots:
        d, n, _how = dependency_digest(root, cache_dir)
        out.append({"name": name, "root": root.relative_to(project).as_posix(), "digest": d})
    return out


def policy_doc(project: Path, cache_dir: Path | None) -> dict:
    return {
        "schema": 2,
        "description": "Local development policy written by `qed-leaf vscode init`: every theorem of the checked files "
                       "(--all-theorems), the three standard axioms, the project's own Lean pin, and its Lake build trees "
                       "pinned by digest. For a release, list explicit targets and add a protected specification.",
        "targets": [],
        "permitted_axioms": list(STANDARD_AXIOMS),
        "required_checkers": list(CHECKERS),
        "track": "completed-proof",
        "toolchain": project_toolchain(project),
        "limits": {"wall_seconds": 1800, "memory_mb": 8192, "max_files": 500, "max_source_bytes": 16 * 1024 * 1024, "jobs": 2},
        "dependencies": dependency_entries(project, cache_dir),
    }


def tasks_doc(python: str, package_root: str) -> dict:
    env = {"PYTHONPATH": package_root, "PYTHONIOENCODING": "utf-8"}
    analyze = ["-m", "qed_leaf", "analyze", "--source", "${workspaceFolder}", "--policy", "${workspaceFolder}/" + POLICY_FILE,
               "--output", "${workspaceFolder}/.qed-leaf", "--local-trust", "--all-theorems", "--format", "diagnostics"]
    matcher = {"owner": "qed-leaf", "source": "QED_LEAF", "fileLocation": "absolute",
               "pattern": {"regexp": PROBLEM_PATTERN, "file": 1, "line": 2, "column": 3, "severity": 4, "message": 5}}
    common = {"type": "process", "command": python, "options": {"cwd": "${workspaceFolder}", "env": env},
              "presentation": {"reveal": "always", "panel": "dedicated", "clear": True}}
    return {"version": "2.0.0", "tasks": [
        {"label": "QED_LEAF: verify current file", **common, "args": analyze + ["--include", "${relativeFile}"],
         "group": "test", "problemMatcher": matcher},
        {"label": "QED_LEAF: verify project", **common, "args": analyze, "group": "test", "problemMatcher": matcher},
        {"label": "QED_LEAF: pin dependencies (after lake build)", **common,
         "args": ["-m", "qed_leaf", "deps", "pin", "--project", "${workspaceFolder}"], "problemMatcher": []},
    ]}


def init(project: Path, force: bool = False) -> dict:
    project = Path(project).resolve()
    if not project.is_dir():
        raise ValueError(f"{project} is not a directory")
    done: dict = {"project": str(project), "written": [], "kept": [], "notes": []}
    cache = project / ".qed-leaf" / "cache"
    policy_path = project / POLICY_FILE
    if policy_path.exists() and not force:
        done["kept"].append(str(policy_path))
    else:
        doc = policy_doc(project, cache)
        policy_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        done["written"].append(str(policy_path))
        if not doc["dependencies"]:
            done["notes"].append("no Lake build found (.lake/): run `lake build`, then the task 'QED_LEAF: pin dependencies'")
    tasks_path = project / ".vscode" / "tasks.json"
    tasks = tasks_doc(sys.executable, str(Path(__file__).resolve().parents[2]))
    if tasks_path.exists() and not force:
        alt = project / ".vscode" / "qed-leaf.tasks.json"
        alt.write_text(json.dumps(tasks, indent=2) + "\n", encoding="utf-8")
        done["kept"].append(str(tasks_path))
        done["written"].append(str(alt))
        done["notes"].append(f"{tasks_path} already exists: copy the tasks from {alt.name} into it (or rerun with --force)")
    else:
        tasks_path.parent.mkdir(parents=True, exist_ok=True)
        tasks_path.write_text(json.dumps(tasks, indent=2) + "\n", encoding="utf-8")
        done["written"].append(str(tasks_path))
    gitignore = project / ".gitignore"
    if gitignore.is_file():
        text = gitignore.read_text(encoding="utf-8")
        if not any(l.strip().strip("/") == ".qed-leaf" for l in text.splitlines()):
            with gitignore.open("a", encoding="utf-8") as f:
                f.write(("" if not text or text.endswith("\n") else "\n") + ".qed-leaf/\n")
            done["notes"].append(".qed-leaf/ added to .gitignore (reports contain theorem statements and source copies)")
    else:
        done["notes"].append("no .gitignore: keep .qed-leaf/ out of version control (reports contain theorem statements)")
    return done


def pin(project: Path, policy_path: Path | None = None) -> dict:
    project = Path(project).resolve()
    policy_path = Path(policy_path).resolve() if policy_path else project / POLICY_FILE
    doc = json.loads(policy_path.read_text(encoding="utf-8"))
    before = {d["name"]: d.get("digest") for d in doc.get("dependencies", [])}
    doc["dependencies"] = dependency_entries(project, project / ".qed-leaf" / "cache")
    policy_path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    changed = sorted(d["name"] for d in doc["dependencies"] if before.get(d["name"]) != d["digest"])
    return {"policy": str(policy_path), "dependencies": len(doc["dependencies"]), "changed": changed}
