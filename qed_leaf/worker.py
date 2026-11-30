"""Isolated Lean worker for the analyzer: snapshot, compile, extract facts.

The worker is the only analyzer component that runs Lean. It

* snapshots a source tree (Lean files only, artifacts refused, everything
  else *ignored and listed*, limits from the policy);
* pins the toolchain the policy names through elan and refuses any other;
* verifies every declared dependency's olean tree against its pinned digest
  before putting it on ``LEAN_PATH``;
* compiles the snapshot's modules in topological *waves* (independent
  modules in parallel), reusing kernel-checked ``.olean`` files from a
  content-addressed cache keyed on the exact Lean binary, the dependency
  digests and the module sources;
* runs a Lean *driver* (``Extract.lean`` for facts; the Advisor has its own)
  in the same workspace and returns what it printed.

Every process record carries the CPU time the child actually got; a timeout
is classified ``compute-bound`` or ``starved-or-blocked`` and a starved one is
retried once. Nothing here decides anything: ``cli.py`` and ``model.py`` do.
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import proc as procutil
from .model import DEFAULT_TOOLCHAIN, TOOLCHAIN_RE, digest

TOOLCHAIN = DEFAULT_TOOLCHAIN
MAX_SOURCE = 2 * 1024 * 1024
MAX_OUTPUT = 16 * 1024 * 1024
# `import Lean` (needed by the semantic adapter) exceeds a 1 GiB `-M` limit on
# Lean 4.33.1 and fails with "(kernel) excessive memory consumption detected".
# 4 GiB is the measured working bound; it is configurable per run so a profile
# can pin a different value.
DEFAULT_MEMORY_MB = 4096
DEFAULT_HEARTBEATS = 200000
ARTIFACT_SUFFIXES = (".olean", ".ilean", ".c", ".o", ".hash", ".trace")
MODULE_PATH = re.compile(r"[A-Za-z][A-Za-z0-9_]*(/[A-Za-z][A-Za-z0-9_]*)*\.lean")
ENV_ALLOWLIST = {"PATH", "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE", "ELAN_HOME", "PATHEXT", "COMSPEC"}


def toolchain_version(toolchain: str) -> str:
    m = TOOLCHAIN_RE.fullmatch(toolchain)
    if not m:
        raise ValueError(f"unsupported toolchain pin {toolchain!r}")
    return m.group(1)


def version_matches(lean_version_output: str, toolchain: str) -> bool:
    """`lean --version` prints e.g. `Lean (version 4.33.1, x86_64-..., commit ..., Release)`."""
    return f"version {toolchain_version(toolchain)}," in lean_version_output


def _included(relative: str, name: str, pattern: str) -> bool:
    """``fnmatch`` where ``*`` already crosses ``/``; a leading ``**/`` means "at any depth, including the root"."""
    pat = pattern[3:] if pattern.startswith("**/") else pattern
    return fnmatch.fnmatch(relative, pat) or fnmatch.fnmatch(name, pat)


IMPORT_LINE = re.compile(r"^import\s+(.+?)\s*$")
# `path:line:col: severity[(code)]: message` — Lean 4.33 adds an optional error code, e.g. error(lean.synthInstanceFailed)
LEAN_MESSAGE = re.compile(r"^(?P<file>.+?\.lean):(?P<line>\d+):(?P<col>\d+): (?P<severity>error|warning|info)"
                          r"(?:\((?P<code>[^)]*)\))?: (?P<message>.*)$")


def parse_lean_messages(output: str) -> list[dict]:
    """Lean's own diagnostics from a compile log: file (snapshot-relative, POSIX), 1-based line, 0-based column
    (Lean's convention), severity, first line of the message plus up to 400 characters of continuation."""
    out: list[dict] = []
    for raw in output.splitlines():
        m = LEAN_MESSAGE.match(raw.strip())
        if m:
            out.append({"file": m["file"].replace("\\", "/"), "line": int(m["line"]), "col": int(m["col"]),
                        "severity": m["severity"], "code": m["code"], "message": m["message"]})
        elif out and raw.strip() and len(out[-1]["message"]) < 400:
            out[-1]["message"] = (out[-1]["message"] + " " + raw.strip())[:400]
    return out


def header_imports(source: str) -> list[str]:
    """Module names imported by a Lean file's header, in order.

    Skips `prelude`, line comments and block comments; stops at the first line that is not an
    import (Lean requires every import to precede every command).
    """
    out: list[str] = []
    depth = 0
    for raw in source.splitlines():
        line = raw
        while True:                       # strip block comments, tracking ones that span lines
            if depth:
                end = line.find("-/")
                if end < 0:
                    line = ""
                    break
                line = line[end + 2:]
                depth -= 1
            start = line.find("/-")
            if start < 0:
                break
            end = line.find("-/", start + 2)
            if end < 0:
                depth += 1
                line = line[:start]
                break
            line = line[:start] + line[end + 2:]
        line = line.split("--", 1)[0].strip()
        if not line or line == "prelude":
            continue
        m = IMPORT_LINE.match(line)
        if not m:
            break
        out.extend(tok for tok in m.group(1).split() if tok)
    return out


SKIPPED_TREES = (".lake", ".git", ".qed-leaf")


def _skipped(base: Path, root: Path, d: str) -> bool:
    return d == ".lake" or (base == root and d in SKIPPED_TREES)


def _walk_sources(root: Path, ignored: list[str]):
    """Every path under ``root`` in sorted order, without descending into Lake's build/package trees, git, or
    QED_LEAF's own output directory.

    The analyzer only ever reads the snapshot's ``.lean`` files and compiles them itself; dependency build
    files come exclusively from digest-verified roots declared in the policy. So ``.lake/`` (which can hold
    Mathlib's hundreds of thousands of files), ``.git/`` and ``.qed-leaf/`` (the default output directory:
    cached oleans and copies of earlier runs' sources) are skipped and listed once, never walked. ``.lake/``
    is skipped at any depth: a nested Lake project's build tree never reaches the compilation either, while
    a build artifact anywhere outside a ``.lake/`` is still yielded and refused by the caller.
    Symlinked directories are yielded (and refused by the caller), never followed.
    """
    for current, dirs, names in os.walk(root, followlinks=False):
        base = Path(current)
        for d in sorted(dirs):
            if _skipped(base, root, d):
                ignored.append((base / d).relative_to(root).as_posix() + "/")
        dirs[:] = sorted(d for d in dirs if not _skipped(base, root, d) and not (base / d).is_symlink())
        for d in sorted(os.listdir(current)):
            p = base / d
            if p.is_symlink():
                yield p
        for n in sorted(names):
            p = base / n
            if not p.is_symlink():
                yield p


def snapshot(root: Path, include: tuple[str, ...] | list[str] = ("**/*.lean",), limits: dict | None = None,
             report: dict | None = None) -> dict[str, str]:
    """Read the Lean sources under ``root``.

    Build artifacts are refused (fail-closed, as in the Gate); any other file
    that is not a Lean module matching ``include`` is ignored and recorded in
    ``report["ignored"]`` rather than aborting the snapshot (Tier 0 #5).
    """
    root = root.resolve()
    include = [pat.replace("\\", "/") for pat in include]   # e.g. VS Code's ${relativeFile} on Windows
    lim = {"max_files": 100, "max_source_bytes": MAX_SOURCE, **(limits or {})}
    files: dict[str, str] = {}
    ignored: list[str] = []
    refused: list[str] = []
    total = 0
    for path in _walk_sources(root, ignored):
        if path.is_symlink():
            raise ValueError("Source snapshots cannot contain symlinks")
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if path.suffix in ARTIFACT_SUFFIXES:
            refused.append(relative)
            continue
        if relative == "lakefile.lean":       # Lake build configuration, never a module of the snapshot
            ignored.append(relative)
            continue
        if path.suffix != ".lean" or not any(_included(relative, path.name, pat) for pat in include):
            ignored.append(relative)
            continue
        if not MODULE_PATH.fullmatch(relative):
            raise ValueError(f"Unsupported module path: {relative}")
        total += path.stat().st_size
        if total > lim["max_source_bytes"] or len(files) >= lim["max_files"]:
            raise ValueError(f"Source snapshot exceeds limits ({lim['max_source_bytes']} bytes / {lim['max_files']} files)")
        files[relative] = path.read_text(encoding="utf-8")
    if refused:
        raise ValueError(f"Source snapshot ships build artifacts, refused: {refused[:5]}")
    if not files:
        raise ValueError("Source snapshot is empty")
    if report is not None:
        report["ignored"] = ignored
        report["refused"] = refused
    return files


def run(command: list[str], cwd: Path, env: dict, timeout: float, retries_on_starved: int = 1) -> dict:
    """Run one process to completion under a wall-clock limit; classify timeouts; retry a starved one."""
    attempts = 0
    while True:
        attempts += 1
        row = _run_once(command, cwd, env, timeout)
        row["attempts"] = attempts
        if row["reason"] == "timeout" and row["timeout_kind"] == "starved-or-blocked" and attempts <= retries_on_starved:
            continue
        return row


def _run_once(command: list[str], cwd: Path, env: dict, timeout: float) -> dict:
    started = time.monotonic()
    before = procutil.rusage_snapshot()
    reason = None
    with tempfile.TemporaryFile() as output:
        try:
            proc = subprocess.Popen(command, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, **procutil.popen_kwargs(new_group=True))
        except OSError as error:
            return {"command": command, "returncode": None, "reason": "missing-binary", "output": str(error), "seconds": 0.0,
                    "cpu_seconds": 0.0, "timeout_kind": None}
        while proc.poll() is None:
            if time.monotonic() - started > timeout:
                reason = "timeout"
            elif os.fstat(output.fileno()).st_size > MAX_OUTPUT:
                reason = "output-limit"
            if reason:
                procutil.kill_tree(proc)
                break
            time.sleep(0.02)
        proc.wait()
        cpu, _rss = procutil.child_cpu_seconds(proc, before)
        output.seek(0)
        raw = output.read(MAX_OUTPUT + 1)
    seconds = round(time.monotonic() - started, 4)
    if reason is None and proc.returncode is not None and proc.returncode < 0:
        reason = "crash"
    return {"command": command, "returncode": proc.returncode, "reason": reason,
            "output": raw[:MAX_OUTPUT].decode("utf-8", errors="replace"),
            "seconds": seconds, "cpu_seconds": round(cpu, 4),
            "timeout_kind": procutil.classify_timeout(cpu, seconds) if reason == "timeout" else None,
            "load_average": procutil.load_average() if reason == "timeout" else None}


# --------------------------------------------------------------------------- workspace


@dataclass
class Workspace:
    work: Path
    env: dict
    lean: str
    version: str
    libdir: Path
    modules: dict[str, str]                      # module name -> relative path
    dependencies: list[dict] = field(default_factory=list)
    logs: list[dict] = field(default_factory=list)
    cache: dict = field(default_factory=lambda: {"hits": [], "misses": [], "dir": None})
    waves: list[list[str]] = field(default_factory=list)
    failure: dict | None = None                  # {"status": "inconclusive", "reason": ...}
    module_keys: dict[str, str] = field(default_factory=dict)
    toolchain: str = TOOLCHAIN
    overlaid: int = 0                            # dependency files linked in because the snapshot shadows their namespace
    lean_digest: str = ""                        # digest of the resolved Lean binary (cache keys)
    messages: list[dict] = field(default_factory=list)  # Lean's own diagnostics from compiling the snapshot


def _cache_get(cache_dir: Path | None, kind: str, key: str, suffix: str) -> Path | None:
    if cache_dir is None:
        return None
    path = cache_dir / kind / f"{key}{suffix}"
    return path if path.is_file() else None


def _cache_put(cache_dir: Path | None, kind: str, key: str, suffix: str, source: Path | None = None,
               data: bytes | None = None) -> None:
    if cache_dir is None:
        return
    target = cache_dir / kind / f"{key}{suffix}"
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + f".{uuid.uuid4().hex}.tmp")
    if source is not None:
        shutil.copyfile(source, tmp)
    else:
        tmp.write_bytes(data or b"")
    os.replace(tmp, target)


def _resolved_lean_digest(lean: str, env: dict, toolchain: str) -> str:
    """Digest of the *toolchain's* lean binary (elan's proxy is the same file for every toolchain)."""
    elan = shutil.which("elan")
    if elan:
        try:
            out = subprocess.run([elan, "which", "lean"], capture_output=True, text=True, timeout=60,
                                 env={**env, "ELAN_TOOLCHAIN": toolchain}).stdout.strip().splitlines()
            if out and Path(out[-1]).is_file():
                from .gate.hashing import digest_file
                return digest_file(Path(out[-1]))
        except (OSError, subprocess.SubprocessError):
            pass
    from .gate.hashing import digest_file
    return digest_file(Path(lean))


def dependency_digest(root: Path, cache_dir: Path | None) -> tuple[str, int, str]:
    """Digest of every loadable build file of a dependency tree (see ``is_dependency_artifact``), amortised across runs.

    A full SHA-256 over a Mathlib-sized tree costs minutes; re-doing it for every candidate would
    dominate a batch. The cache stores the digest together with a manifest of every file's relative
    path, size, mtime, inode and ctime; the digest is reused only while that manifest is byte-for-byte
    identical, and any changed, added or removed file forces a full re-hash. Returns (digest, files, how)
    with ``how`` in {"hashed", "stat-cache"} so a report shows which it was.

    Size and mtime alone can be restored by whoever overwrote a file (red team r23); on POSIX the ctime
    is kernel-maintained and moves on every write or rename, and the inode changes on a replace, so a
    forged file never hits the cache there. On Windows ``st_ctime`` is the creation time, so an in-place
    overwrite that restores mtime still hits the cache: the stat cache is a convenience of this fast
    path only. The release Gate (``gate.manifest.resolve_dependency``) always hashes the whole tree.
    """
    from .gate.hashing import digest_tree, is_dependency_artifact as include
    manifest = []
    for path in sorted(root.rglob("*")):
        if path.is_file() and include(path.relative_to(root).as_posix()):
            st = path.stat()
            manifest.append([path.relative_to(root).as_posix(), st.st_size, st.st_mtime_ns, st.st_ino, st.st_ctime_ns])
    key = digest({"root": str(root), "manifest": manifest})
    cached = _cache_get(cache_dir, "dependency", key, ".json")
    if cached:
        doc = json.loads(cached.read_text(encoding="utf-8"))
        return doc["digest"], doc["files"], "stat-cache"
    tree_digest, files = digest_tree(root, include=include)
    _cache_put(cache_dir, "dependency", key, ".json", data=json.dumps({"digest": tree_digest, "files": len(files)}).encode())
    return tree_digest, len(files), "hashed"


def overlay_shadowed(work: Path, snapshot_files: dict[str, str] | list[str], roots: list[Path]) -> int:
    """Make a dependency's modules visible when the snapshot shadows their root namespace.

    Lean resolves a module's root component (``Proj`` in ``Proj.A.B``) to the *first* search-path
    entry holding a ``Proj/`` directory or ``Proj.olean``. The work directory comes first, so once
    the snapshot contains ``Proj/...`` every other ``Proj.*`` module is looked up there and the
    (digest-verified) dependency tree is never consulted. For each root namespace the snapshot occupies, the
    loadable build files of dependency modules *not* in the snapshot are hard-linked (copied where links are
    impossible) into the work tree, first dependency in search-path order winning, exactly as Lean would have
    resolved them. The snapshot's own modules are never overlaid: they are compiled from source. Returns the
    number of files linked.
    """
    from .gate.hashing import is_dependency_artifact
    rels = list(snapshot_files)
    tops = sorted({rel.split("/")[0].removesuffix(".lean") for rel in rels})
    own = {rel[:-len(".lean")] for rel in rels}
    linked = 0
    for root in roots:
        for top in tops:
            candidates = [p for p in (root / top).rglob("*") if p.is_file()] if (root / top).is_dir() else []
            candidates += [p for p in root.glob(top + ".*") if p.is_file()]
            for src in candidates:
                rel = src.relative_to(root).as_posix()
                if not is_dependency_artifact(rel) or rel.split(".", 1)[0] in own:
                    continue
                dst = work / rel
                if dst.exists():
                    continue
                dst.parent.mkdir(parents=True, exist_ok=True)
                try:
                    os.link(src, dst)
                except OSError:
                    shutil.copyfile(src, dst)
                linked += 1
    return linked


def prepare_workspace(files: dict[str, str], timeout: float = 60, memory_mb: int = DEFAULT_MEMORY_MB,
                      heartbeats: int = DEFAULT_HEARTBEATS, toolchain: str = TOOLCHAIN,
                      dependencies: list[dict] | tuple = (), cache_dir: Path | None = None, jobs: int = 1,
                      run_root: Path | None = None) -> Workspace:
    """Probe the pinned Lean, verify dependencies, write the snapshot and compile every module."""
    lean = shutil.which("lean")
    logs: list[dict] = []
    ws = Workspace(work=Path(), env={}, lean=lean or "", version="", libdir=Path(), modules={}, logs=logs, toolchain=toolchain)
    ws.cache["dir"] = str(cache_dir) if cache_dir else None
    if not lean:
        ws.failure = {"status": "inconclusive", "reason": "Lean executable unavailable"}
        return ws
    env = {k: v for k, v in os.environ.items() if k.upper() in ENV_ALLOWLIST}
    # The toolchain is a policy input, never a property of the working
    # directory: pin it for the elan proxies so a missing or different
    # `lean-toolchain` next to the run directory cannot select another Lean.
    env["ELAN_TOOLCHAIN"] = toolchain
    run_root = run_root or (Path.cwd() / ".qed-leaf" / "runs")
    run_root.mkdir(parents=True, exist_ok=True)
    work = run_root / f"run-{uuid.uuid4().hex}"
    work.mkdir()
    ws.work, ws.env = work, env

    # --- toolchain probe (cached on the resolved binary's digest) ---------------------------------
    lean_digest = _resolved_lean_digest(lean, env, toolchain)
    ws.lean_digest = lean_digest
    probe_key = digest({"lean": lean_digest, "toolchain": toolchain})
    cached = _cache_get(cache_dir, "probe", probe_key, ".json")
    if cached:
        probe = json.loads(cached.read_text(encoding="utf-8"))
        ws.cache["hits"].append("probe")
    else:
        libdir_row = run([lean, "--print-libdir"], work, env, timeout)
        logs.append(libdir_row)
        if libdir_row["returncode"] or libdir_row["reason"]:
            ws.failure = {"status": "inconclusive", "reason": "Lean library path unavailable"}
            return ws
        version = run([lean, "--version"], work, env, timeout)
        logs.append(version)
        if version["returncode"] or version["reason"]:
            ws.failure = {"status": "inconclusive", "reason": "Unsupported or unavailable Lean version"}
            return ws
        probe = {"libdir": libdir_row["output"].strip(), "version": version["output"].strip()}
        ws.cache["misses"].append("probe")
        _cache_put(cache_dir, "probe", probe_key, ".json", data=json.dumps(probe).encode())
    if not version_matches(probe["version"], toolchain):
        ws.failure = {"status": "inconclusive",
                      "reason": f"Unsupported or unavailable Lean version: pinned {toolchain}, found {probe['version'][:80]!r}"}
        return ws
    ws.version, ws.libdir = probe["version"], Path(probe["libdir"])

    # --- dependencies: verify each olean tree's digest before trusting it ------------------------
    lean_path = [str(work)]
    from .gate.hashing import digest_tree
    for dep in dependencies:
        root = Path(dep["root"]).resolve()
        if not root.is_dir():
            ws.failure = {"status": "inconclusive", "reason": f"dependency {dep['name']}: olean root {root} missing"}
            return ws
        try:
            tree_digest, n_files, how = dependency_digest(root, cache_dir)
        except (ValueError, OSError) as error:
            ws.failure = {"status": "inconclusive", "reason": f"dependency {dep['name']}: {error}"}
            return ws
        if tree_digest != dep["digest"]:
            ws.failure = {"status": "inconclusive",
                          "reason": f"dependency digest mismatch: {dep['name']} {tree_digest[:12]} != pinned {dep['digest'][:12]}"}
            return ws
        ws.dependencies.append({"name": dep["name"], "root": str(root), "digest": tree_digest, "files": n_files, "verified": how,
                                **({k: dep[k] for k in ("rev", "url") if k in dep})})
        lean_path.append(str(root))
    lean_path.append(str(ws.libdir))
    env["LEAN_PATH"] = os.pathsep.join(lean_path)
    deps_digest = digest([d["digest"] for d in ws.dependencies])

    # --- write the snapshot; let Lean compute the intra-snapshot import graph ---------------------
    modules = {path[:-5].replace("/", "."): path for path in files}
    ws.modules = modules
    for relative, content in files.items():
        destination = work / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")
    ws.overlaid = overlay_shadowed(work, files, [Path(d["root"]) for d in ws.dependencies])
    # The intra-snapshot import graph comes from each module's header (`import A B.C` lines before the
    # first command). `lean --deps` cannot be used here: it resolves imports to .olean files, which do
    # not exist yet for modules of the same snapshot. Any import the header parser misses shows up as
    # a compile failure below (inconclusive), never as a pass.
    dependencies_of: dict[str, set[str]] = {}
    for name, relative in modules.items():
        dependencies_of[name] = {imp for imp in header_imports(files[relative]) if imp in modules}

    # --- compile in topological waves, cache-first -----------------------------------------------
    pending = set(modules)
    keys: dict[str, str] = {}
    while pending:
        ready = sorted(name for name in pending if not dependencies_of[name] & pending)
        if not ready:
            ws.failure = {"status": "inconclusive", "reason": "Cyclic or unresolved module dependencies"}
            return ws
        ws.waves.append(ready)
        for name in ready:
            keys[name] = digest({"lean": lean_digest, "deps": deps_digest, "module": name, "source": files[modules[name]],
                                 "imports": sorted(keys[d] for d in dependencies_of[name])})

        def compile_one(name: str) -> tuple[str, dict | None, bool, str]:
            path = modules[name]
            olean = (work / path).with_suffix(".olean")
            cached_olean = _cache_get(cache_dir, "olean", keys[name], ".olean")
            if cached_olean:
                olean.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(cached_olean, olean)
                cached_log = _cache_get(cache_dir, "olean", keys[name], ".log")
                return name, None, True, cached_log.read_text(encoding="utf-8") if cached_log else ""
            row = run([lean, "-M", str(memory_mb), "-T", str(heartbeats), "-o", str(olean), path], work, env, timeout)
            if not (row["reason"] or row["returncode"]) and olean.is_file():
                _cache_put(cache_dir, "olean", keys[name], ".olean", source=olean)
                # Lean's messages travel with the olean, so a warm run still reports every `sorry` site
                _cache_put(cache_dir, "olean", keys[name], ".log", data=row["output"].encode("utf-8"))
            return name, row, False, row["output"]

        with ThreadPoolExecutor(max_workers=max(1, min(jobs, len(ready)))) as pool:
            results = list(pool.map(compile_one, ready))
        for name, row, hit, output in results:
            (ws.cache["hits"] if hit else ws.cache["misses"]).append(name)
            if row is not None:
                logs.append(row)
            ws.messages.extend(parse_lean_messages(output))
        failed = [(name, row) for name, row, _, _ in results if row is not None and (row["reason"] or row["returncode"])]
        if failed:
            name, row = failed[0]
            ws.failure = {"status": "inconclusive", "reason": row["reason"] or "Lean build failed", "module": name,
                          "detail": row["output"][:2000]}
            return ws
        pending -= set(ready)
    ws.module_keys = keys
    return ws


# The Lean adapters, each compiled as its own module before any candidate module is in scope.
ADAPTERS = {
    "QEDLeafAdapterExtract": Path(__file__).with_name("Extract.lean"),
    "QEDLeafAdapterVacuity": Path(__file__).with_name("Vacuity.lean"),
    "QEDLeafAdapterMutate": Path(__file__).parent / "advisor" / "Mutate.lean",
    "QEDLeafAdapterFidelity": Path(__file__).parent / "advisor" / "Fidelity.lean",
}
ARGS_FILE = "qedleaf-args.json"


def adapter_digest(module: str) -> str:
    return digest({"module": module, "source": ADAPTERS[module].read_text(encoding="utf-8")})


def install_adapter(ws: Workspace, module: str, timeout: float, memory_mb: int = DEFAULT_MEMORY_MB) -> dict | None:
    """Compile (or restore from cache) the adapter module into the workspace root; returns a failure or None.

    The adapter imports only `Lean`, so compiling it on its own guarantees that no notation, macro or
    elaborator a candidate declares can change how QED_LEAF's own reporting code is parsed or elaborated.
    """
    olean = ws.work / f"{module}.olean"
    if olean.is_file():
        return None
    cache_dir = Path(ws.cache["dir"]) if ws.cache.get("dir") else None
    key = digest({"lean": ws.lean_digest, "adapter": adapter_digest(module)})
    cached = _cache_get(cache_dir, "adapter", key, ".olean")
    if cached:
        shutil.copyfile(cached, olean)
        ws.cache["hits"].append(f"adapter:{module}")
        return None
    (ws.work / f"{module}.lean").write_text(ADAPTERS[module].read_text(encoding="utf-8"), encoding="utf-8")
    row = run([ws.lean, "-M", str(memory_mb), "-o", str(olean), f"{module}.lean"], ws.work, ws.env, timeout)
    ws.logs.append(row)
    if row["reason"] or row["returncode"] or not olean.is_file():
        return {"status": "inconclusive", "reason": f"adapter {module} failed to compile", "detail": row["output"][:2000]}
    ws.cache["misses"].append(f"adapter:{module}")
    _cache_put(cache_dir, "adapter", key, ".olean", source=olean)
    return None


def driver_file(adapter: str, keyword: str, modules: list[str], prelude: str = "") -> str:
    """The whole driver: imports, then a bare keyword. Nothing else is parsed under the candidate's notation."""
    imports = "\n".join(f"import {m}" for m in sorted(modules))
    return f"import Lean\nimport {adapter}\n{imports}\n\n{prelude}{keyword}\n"


def run_driver(ws: Workspace, driver_name: str, source: str, marker: str, timeout: float,
               memory_mb: int = DEFAULT_MEMORY_MB, heartbeats: int = DEFAULT_HEARTBEATS,
               cache_key: str | None = None, adapter: str | None = None, args: dict | None = None) -> dict:
    """Run a Lean script in the workspace and return the single ``marker=`` line it printed (parsed JSON).

    ``adapter`` is compiled into the workspace first; ``args`` are written to ``qedleaf-args.json``.
    Returns ``{"status": "passed", "value": ..., "cached": bool}`` or ``{"status": "inconclusive", "reason": ...}``.
    """
    cache_dir = Path(ws.cache["dir"]) if ws.cache.get("dir") else None
    if cache_key:
        cached = _cache_get(cache_dir, "driver", cache_key, ".json")
        if cached:
            ws.cache["hits"].append(driver_name)
            return {"status": "passed", "value": json.loads(cached.read_text(encoding="utf-8")), "cached": True}
    if adapter:
        failure = install_adapter(ws, adapter, timeout, memory_mb)
        if failure:
            return failure
    if args is not None:
        (ws.work / ARGS_FILE).write_text(json.dumps(args), encoding="utf-8")
    path = ws.work / f"{driver_name}.lean"
    path.write_text(source, encoding="utf-8")
    row = run([ws.lean, "-M", str(memory_mb), "-T", str(heartbeats), path.name], ws.work, ws.env, timeout)
    ws.logs.append(row)
    if row["reason"] or row["returncode"]:
        return {"status": "inconclusive", "reason": row["reason"] or f"{driver_name} failed", "detail": row["output"][:2000]}
    lines = [line.removeprefix(marker + "=") for line in row["output"].splitlines() if line.startswith(marker + "=")]
    if len(lines) != 1:
        return {"status": "inconclusive", "reason": f"Missing or ambiguous {driver_name} output"}
    try:
        value = json.loads(lines[0])
    except json.JSONDecodeError as error:
        return {"status": "inconclusive", "reason": f"{driver_name} output is not JSON: {error}"}
    if cache_key:
        ws.cache["misses"].append(driver_name)
        _cache_put(cache_dir, "driver", cache_key, ".json", data=json.dumps(value).encode())
    return {"status": "passed", "value": value, "cached": False}


def extract_driver_source(modules: list[str]) -> str:
    return driver_file("QEDLeafAdapterExtract", "qed_leaf_extract", modules)


def validate_facts(facts: object) -> list[dict]:
    if not isinstance(facts, list) or len(facts) > 100000:
        raise ValueError("Invalid fact count")
    if len({f.get("name") for f in facts if isinstance(f, dict)}) != len(facts):
        raise ValueError("Duplicate declarations")
    required_str = ("name", "module", "kind", "type", "type_canon")
    required_arr = ("levels", "axioms", "type_axioms", "type_deps")
    for fact in facts:
        if not isinstance(fact, dict) or not set(required_str + required_arr) <= set(fact):
            raise ValueError("Invalid fact schema")
        if any(not isinstance(fact[k], str) for k in required_str):
            raise ValueError("Invalid fact type")
        if any(not isinstance(fact[k], list) or any(not isinstance(v, str) for v in fact[k]) for k in required_arr):
            raise ValueError("Invalid fact arrays")
    return sorted(facts, key=lambda f: f["name"])


def extract(files: dict[str, str], timeout: float = 60, memory_mb: int = DEFAULT_MEMORY_MB,
            heartbeats: int = DEFAULT_HEARTBEATS, toolchain: str = TOOLCHAIN, dependencies: list[dict] | tuple = (),
            cache_dir: Path | None = None, jobs: int = 1, extra_names: list[str] | tuple = (),
            run_root: Path | None = None) -> dict:
    """Compile the snapshot and extract per-declaration facts with the Lean adapter."""
    ws = prepare_workspace(files, timeout, memory_mb, heartbeats, toolchain, dependencies, cache_dir, jobs, run_root)
    base = {"logs": ws.logs, "cache": {k: v for k, v in ws.cache.items() if k != "dir"}, "waves": ws.waves,
            "dependencies": ws.dependencies, "overlaid": ws.overlaid, "messages": ws.messages,
            "run_dir": str(ws.work) if ws.work != Path() else None}
    if ws.failure:
        return {**ws.failure, **base}
    key = digest({"adapter": adapter_digest("QEDLeafAdapterExtract"), "modules": sorted(ws.module_keys.items()),
                  "extra": sorted(extra_names)})
    result = run_driver(ws, "QEDLeafAudit", extract_driver_source(sorted(ws.modules)), "QED_LEAF_FACTS",
                        timeout, memory_mb, heartbeats, cache_key=key, adapter="QEDLeafAdapterExtract",
                        args={"modules": sorted(ws.modules), "names": sorted(extra_names)})
    base["cache"] = {k: v for k, v in ws.cache.items() if k != "dir"}
    if result["status"] != "passed":
        return {**result, **base}
    try:
        facts = validate_facts(result["value"])
    except (ValueError, KeyError, TypeError, AttributeError) as error:
        return {"status": "inconclusive", "reason": str(error), **base}
    return {"status": "passed", "facts": facts, "version": ws.version, "toolchain": toolchain, **base}
