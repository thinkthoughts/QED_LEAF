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
import threading
from dataclasses import dataclass, field
from pathlib import Path

from .hashing import digest_tree

# One path component per module-name component, spelled as a Lean identifier atom: Unicode word characters (letters
# of any script, digits, subscripts such as `₂`, `_`) and `'`, `!`, `?`, not starting with a digit. No dots inside a
# component, so no `..`. The Riemann Hypothesis development has `Divisors₂/…` and `HypothesesZ'.lean`; an ASCII-only
# pattern left 223 of its files out of the workspace and its build failed after 14 hours.
MODULE_COMPONENT = r"(?!\d)[\w'!?]+"
MODULE_PATH = re.compile(rf"{MODULE_COMPONENT}(?:/{MODULE_COMPONENT})*\.lean")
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
    source_roots: list[str] = field(default_factory=list)
    unnameable: list[str] = field(default_factory=list)   # .lean files in a candidate tree whose path is no module name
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
                      limits: dict, protected_modules: list[str] | tuple = (),
                      source_roots: list[str] | tuple = ()) -> CandidateReport:
    """Classify every file the candidate ships. A file under a *protected* module's name (``Challenge.lean``,
    ``Challenge/…``) is refused outright (red team r13): it could only be an attempt to replace the specification.

    The candidate's files are those under a candidate module (``Main.lean``, ``Main/…``) or under a *source root*
    (``Development/…``): a module tree the profile admits without a root file of its own. Only the candidate
    modules need a root file; they are what the Gate builds and exports."""
    report = CandidateReport()
    root = candidate_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"candidate directory {candidate_dir} does not exist")
    wanted = {m.replace(".", "/") + ".lean": m for m in candidate_modules}
    trees = set(candidate_modules) | set(source_roots)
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
        top = rel.split("/")[0].removesuffix(".lean")
        if path.suffix == ".lean" and not MODULE_PATH.fullmatch(rel) and top in trees:
            # candidate code the workspace cannot carry under a module name: never leave it out silently (a build
            # that imports it would fail hours later), the Gate stops before building
            report.unnameable.append(rel)
            continue
        if path.suffix != ".lean" or not MODULE_PATH.fullmatch(rel):
            report.ignored.append(rel)
            continue
        if top in protected_modules:
            report.refused.append(rel)
            continue
        if top not in trees:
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
    report.source_roots = list(source_roots)
    return report


class SetupJsonReaper:
    """Deletes Lake's per-module ``.setup.json`` once the module is built, beside a running build.

    Lake writes ``.lake/build/ir/<Module>.setup.json`` for every module it builds, listing the module's whole import
    closure. The Riemann Hypothesis development's notes measure about 6 MB each, around a terabyte over its modules,
    and the Gate's workspace may sit in a RAM-backed ``/tmp``. A module's file is not needed once the module is built
    (its ``.trace`` in ``lib/lean`` is newer), and deleting it leaves the build up to date.

    It runs outside the sandbox while candidate code builds, so it trusts nothing the build wrote: it starts only if
    ``ir`` is a real directory inside the workspace (never a link out of it), never follows a linked directory, and
    deletes only regular names ending in ``.setup.json`` (unlinking a link removes the link, not its target)."""

    def __init__(self, build_dir: Path, work: Path, interval: float = 120.0):
        self.ir = Path(build_dir) / "ir"
        self.lib = Path(build_dir) / "lib" / "lean"
        self.work = Path(work)
        self.interval = interval
        self.files = 0
        self.bytes = 0
        self.refused = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _safe_root(self) -> bool:
        if not self.ir.is_dir():
            return False
        node = self.ir
        while node != self.work and node != node.parent:
            if node.is_symlink():
                self.refused = f"{node} is a link"
                return False
            node = node.parent
        try:
            self.ir.resolve().relative_to(self.work.resolve())
        except ValueError:
            self.refused = f"{self.ir} resolves outside the workspace"
            return False
        return True

    def sweep(self) -> None:
        if self.refused or not self._safe_root():
            return
        for dirpath, _dirs, files in os.walk(self.ir, followlinks=False):
            for f in files:
                if not f.endswith(".setup.json"):
                    continue
                setup = Path(dirpath, f)
                trace = self.lib / setup.parent.relative_to(self.ir) / (f[: -len(".setup.json")] + ".trace")
                try:
                    st = setup.lstat()
                    if trace.stat().st_mtime > st.st_mtime:
                        setup.unlink()
                        self.files += 1
                        self.bytes += st.st_size
                except OSError:
                    continue

    def __enter__(self) -> "SetupJsonReaper":
        def loop():
            while not self._stop.wait(self.interval):
                self.sweep()
        self._thread = threading.Thread(target=loop, name="setup-json-reaper", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> bool:
        self._stop.set()
        if self._thread is not None:
            self._thread.join()
        self.sweep()
        return False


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
