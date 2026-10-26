"""Workspace assembly: protected specification + candidate → fresh Lake workspace.

The Gate never builds in place. It creates a fresh directory containing

* the trusted ``lakefile.toml`` and the *profile's* ``lean-toolchain`` from the
  protected spec tree (never the candidate's);
* the protected modules;
* the candidate's ``.lean`` files, restricted to the candidate modules the
  profile names.

Anything else the candidate ships — a ``lakefile``, ``lean-toolchain``,
``lake-manifest.json``, a ``.lake`` directory, ``.olean`` files — is refused
or ignored and recorded: pins are Gate inputs, artifacts are Gate outputs.
"""
from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from .hashing import digest_tree

MODULE_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(/[A-Za-z_][A-Za-z0-9_]*)*\.lean")
CANDIDATE_PIN_FILES = ("lean-toolchain", "lake-manifest.json", "lakefile.toml", "lakefile.lean")


@dataclass
class Snapshot:
    root: Path
    digest: str
    files: dict[str, str]


@dataclass
class CandidateReport:
    digest: str = ""
    files: dict[str, str] = field(default_factory=dict)
    modules: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)      # hard refusals (artifacts)
    ignored: list[str] = field(default_factory=list)      # files not part of the candidate modules
    pins_match: bool = True
    pin_notes: list[str] = field(default_factory=list)


def snapshot_protected(spec_dir: Path) -> Snapshot:
    digest, files = digest_tree(spec_dir, include=lambda rel: not rel.startswith(".lake/"))
    for required in ("lakefile.toml", "lean-toolchain", "lake-manifest.json"):
        if required not in files:
            raise ValueError(f"protected spec {spec_dir} lacks {required} (dependency pins are a Gate input)")
    return Snapshot(spec_dir.resolve(), digest, files)


def inspect_candidate(candidate_dir: Path, candidate_modules: list[str], profile_toolchain: str,
                      limits: dict, protected_modules: list[str] | tuple = ()) -> CandidateReport:
    """Classify every file the candidate ships. A file under a *protected* module's name (``Challenge.lean``,
    ``Challenge/…``) is refused outright (red team r13): it could only be an attempt to replace the specification."""
    report = CandidateReport()
    root = candidate_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"candidate directory {candidate_dir} does not exist")
    wanted = {m.replace(".", "/") + ".lean": m for m in candidate_modules}
    # a module may also have sub-files: Foo/Bar.lean belongs to module Foo
    total = 0
    count = 0
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"symlink refused in candidate: {path}")
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if rel.startswith(".lake/") or path.suffix in (".olean", ".ilean", ".c", ".o", ".hash", ".trace") or rel.startswith(".git/"):
            report.refused.append(rel)
            continue
        if rel in CANDIDATE_PIN_FILES:
            content = path.read_text(encoding="utf-8", errors="replace").strip()
            if rel == "lean-toolchain":
                if content != profile_toolchain:
                    report.pins_match = False
                    report.pin_notes.append(f"candidate lean-toolchain {content!r} != profile {profile_toolchain!r}")
                else:
                    report.pin_notes.append("candidate lean-toolchain agrees with the profile (ignored anyway)")
            else:
                report.pins_match = False
                report.pin_notes.append(f"candidate ships {rel}; build configuration is a Gate input")
            report.ignored.append(rel)
            continue
        if path.suffix != ".lean" or not MODULE_PATH.fullmatch(rel):
            report.ignored.append(rel)
            continue
        top = rel.split("/")[0].removesuffix(".lean")
        if top in protected_modules:
            report.refused.append(rel)
            continue
        if top not in candidate_modules:
            report.ignored.append(rel)
            continue
        count += 1
        total += path.stat().st_size
        if count > limits.get("max_files", 100) or total > limits.get("max_source_bytes", 2 * 1024 * 1024):
            raise ValueError("candidate exceeds the profile's file-count or size limits")
        report.files[rel] = path.read_text(encoding="utf-8")
    missing = [m for m, rel in ((m, r) for r, m in wanted.items()) if m.replace(".", "/") + ".lean" not in report.files]
    if missing:
        raise ValueError(f"candidate lacks root files for modules {missing}")
    from .hashing import digest_json
    report.digest = digest_json({k: v for k, v in report.files.items()})
    report.modules = list(candidate_modules)
    return report


def assemble(work: Path, protected: Snapshot, candidate: CandidateReport, protected_modules: list[str],
             dependencies: list[dict] | tuple = ()) -> dict[str, str]:
    """Create the workspace; returns the import-closure file map (relative path → digest).

    A pinned dependency with a ``package_dir`` (a Lake package checkout including its ``.lake/build``)
    is linked into ``.lake/packages/<name>`` so the sandboxed, network-less ``lake build`` resolves it
    offline; its olean digest was verified by the manifest before we get here.
    """
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    closure: dict[str, str] = {}
    for rel, digest in protected.files.items():
        if rel.startswith(".lake/"):
            continue
        src = protected.root / rel
        dst = work / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        closure[rel] = digest
    for rel, content in candidate.files.items():
        dst = work / rel
        if dst.exists():
            raise ValueError(f"candidate file {rel} collides with protected material")
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_text(content, encoding="utf-8")
    (work / ".lake").mkdir(exist_ok=True)
    for dep in dependencies:
        if not dep.get("package_dir"):
            continue
        link = work / ".lake" / "packages" / dep["name"]
        link.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(dep["package_dir"], link, target_is_directory=True)
        except (OSError, NotImplementedError):
            shutil.copytree(dep["package_dir"], link, symlinks=False)
        closure[f".lake/packages/{dep['name']}"] = dep.get("olean_digest") or ""
    for rel in candidate.files:
        from .hashing import digest_file
        closure[rel] = digest_file(work / rel)
    return closure
