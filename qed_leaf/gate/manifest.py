"""Tool manifest: resolve every pinned binary, hash it, and compare with the profile.

Resolution order for a standalone tool ``NAME``: ``$QEDLEAF_TOOL_<NAME>``
(with ``-`` mapped to ``_``), then ``$QEDLEAF_TOOLS_DIR/<name>``, then
``PATH`` (``<name>.exe`` is also tried on Windows). The Lean toolchain root
comes from ``$QEDLEAF_TOOLCHAIN_ROOT`` or, failing that, from ``elan which
lean`` for the profile's toolchain name. Pinned dependency trees are resolved
from the profile's ``package_dir``/``olean_root`` (relative paths against
``$QEDLEAF_DEPS_DIR``) and every ``.olean``/``.ilean`` under them is digested
and compared with ``olean_digest`` before any of it reaches ``LEAN_PATH``.

Anything that does not resolve, does not hash to the pinned digest, or
reports a different version is a *problem*; the Gate maps every problem to
``inconclusive`` before running any candidate code.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from ..sandbox import landlock
from .hashing import digest_file, digest_tree, is_dependency_artifact
from .profile import BASE_TOOLCHAIN_BINARIES, Profile, toolchain_binaries

TOOLCHAIN_BINARIES = BASE_TOOLCHAIN_BINARIES   # a profile's `kind: toolchain` checkers and exporter add to these
IS_WINDOWS = sys.platform.startswith("win")


@dataclass
class ToolManifest:
    toolchain_root: str = ""
    toolchain: dict = field(default_factory=dict)
    binaries: dict = field(default_factory=dict)
    sandbox: dict = field(default_factory=dict)
    capabilities: dict = field(default_factory=dict)
    dependencies: list[dict] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems

    def path(self, name: str) -> str | None:
        entry = self.binaries.get(name)
        return entry.get("path") if entry else None

    def to_json(self) -> dict:
        return {"toolchain_root": self.toolchain_root, "toolchain": self.toolchain, "binaries": self.binaries,
                "sandbox": self.sandbox, "capabilities": self.capabilities, "dependencies": self.dependencies,
                "problems": list(self.problems), "notes": list(self.notes)}


def _run(cmd: list[str], env: dict, timeout: float = 60) -> tuple[int | None, str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    return proc.returncode, proc.stdout + proc.stderr


def _executable(path: Path) -> Path | None:
    if path.is_file():
        return path
    if IS_WINDOWS and path.with_suffix(".exe").is_file():
        return path.with_suffix(".exe")
    return None


def resolve_toolchain_root(profile: Profile, env: dict) -> tuple[str | None, str | None]:
    root = env.get("QEDLEAF_TOOLCHAIN_ROOT")
    if root:
        return (root, None) if _executable(Path(root, "bin", "lean")) else (None, f"QEDLEAF_TOOLCHAIN_ROOT has no bin/lean: {root}")
    elan = shutil.which("elan", path=env.get("PATH"))
    if not elan:
        return None, "neither QEDLEAF_TOOLCHAIN_ROOT nor elan is available"
    code, out = _run([elan, "which", "lean"], {**env, "ELAN_TOOLCHAIN": profile.toolchain["name"]})
    if code != 0:
        return None, f"elan cannot resolve {profile.toolchain['name']}: {out.strip()[:200]}"
    lean = Path(out.strip().splitlines()[-1]).resolve()
    return str(lean.parent.parent), None


def resolve_tool(name: str, env: dict) -> str | None:
    key = "QEDLEAF_TOOL_" + name.upper().replace("-", "_")
    if env.get(key):
        found = _executable(Path(env[key]))
        return str(found) if found else None
    tools_dir = env.get("QEDLEAF_TOOLS_DIR")
    if tools_dir:
        found = _executable(Path(tools_dir, name))
        if found:
            return str(found)
    return shutil.which(name, path=env.get("PATH"))


def probe_lake_capabilities(lake: str, env: dict) -> dict:
    """Record what the *pinned* Lake actually offers; never assume."""
    caps = {"lake_check": False, "lake_comparator": False, "lake_paranoid": False, "probed_with": ""}
    code, out = _run([lake, "--version"], env)
    caps["probed_with"] = out.strip().splitlines()[0] if out.strip() else "unknown"
    code, helptext = _run([lake, "--help"], env)
    if code == 0:
        lines = [ln.strip() for ln in helptext.splitlines()]
        caps["lake_check"] = any(re.match(r"check\s", ln) for ln in lines)
        caps["lake_comparator"] = any(re.match(r"comparator\s", ln) for ln in lines)
    if caps["lake_check"] or caps["lake_comparator"]:
        sub = "comparator" if caps["lake_comparator"] else "check"
        code, sub_help = _run([lake, sub, "--help"], env)
        caps["lake_paranoid"] = code == 0 and "--paranoid" in sub_help
    return caps


def resolve_dependency(pkg: dict, env: dict) -> dict:
    """Locate a pinned dependency's olean tree, digest it and compare with the profile.

    Returns an entry with ``problem`` set when the tree is missing or does not match."""
    entry = {"name": pkg["name"], "url": pkg.get("url", ""), "rev": pkg.get("rev", ""),
             "olean_digest": pkg.get("olean_digest"), "package_dir": None, "olean_root": None, "files": 0, "problem": None}
    if "package_dir" not in pkg and "olean_root" not in pkg:
        entry["problem"] = None if not pkg.get("olean_digest") else f"dependency-unresolved: {pkg['name']} pins a digest but no tree"
        return entry
    base = Path(env.get("QEDLEAF_DEPS_DIR", "")) if env.get("QEDLEAF_DEPS_DIR") else Path.cwd()
    if "package_dir" in pkg:
        pdir = Path(pkg["package_dir"])
        pdir = pdir if pdir.is_absolute() else (base / pdir)
        entry["package_dir"] = str(pdir.resolve())
        root = Path(pkg["olean_root"]) if "olean_root" in pkg else pdir / ".lake" / "build" / "lib" / "lean"
    else:
        root = Path(pkg["olean_root"])
    root = root if root.is_absolute() else (base / root)
    entry["olean_root"] = str(root.resolve())
    if not root.is_dir():
        entry["problem"] = f"dependency-missing: {pkg['name']} olean root {root} not found"
        return entry
    try:
        tree_digest, files = digest_tree(root, include=is_dependency_artifact)
    except (ValueError, OSError) as error:
        entry["problem"] = f"dependency-unreadable: {pkg['name']}: {error}"
        return entry
    entry["files"] = len(files)
    entry["actual_digest"] = tree_digest
    if tree_digest != pkg.get("olean_digest"):
        entry["problem"] = f"dependency-digest-mismatch: {pkg['name']} {tree_digest[:12]} != pinned {str(pkg.get('olean_digest'))[:12]}"
    return entry


def build(profile: Profile, env: dict | None = None) -> ToolManifest:
    env = dict(os.environ if env is None else env)
    manifest = ToolManifest()
    pinned = profile.doc["binaries"]
    # lean, lake, leanchecker, and whatever the profile declares bundled with the toolchain (keyed by checker name)
    toolchain_bins = toolchain_binaries(profile.doc)

    root, problem = resolve_toolchain_root(profile, env)
    if problem:
        manifest.problems.append(f"toolchain: {problem}")
    else:
        manifest.toolchain_root = root
        bin_dir = Path(root, "bin")
        for name, exe in toolchain_bins.items():
            path = _executable(bin_dir / exe)
            entry = {"path": str(path or bin_dir / exe), "kind": "toolchain", "executable": exe}
            if path is None:
                manifest.problems.append(f"missing-binary: {name} ({exe}) not in {bin_dir}")
                entry["sha256"] = None
            else:
                entry["sha256"] = digest_file(path)
                expected = pinned.get(name, {}).get("sha256")
                entry["expected"] = expected
                if expected is None:
                    manifest.problems.append(f"unpinned-binary: {name} has no sha256 in the profile")
                elif expected != entry["sha256"]:
                    manifest.problems.append(f"hash-mismatch: {name} {entry['sha256'][:12]} != pinned {expected[:12]}")
            manifest.binaries[name] = entry
        tool_env = {**env, "PATH": f"{bin_dir}{os.pathsep}{env.get('PATH', '')}", "ELAN_TOOLCHAIN": profile.toolchain["name"]}
        code, out = _run([manifest.binaries["lean"]["path"]], tool_env) if False else _run([manifest.binaries["lean"]["path"], "--version"], tool_env)
        manifest.toolchain["lean_version_string"] = out.strip()
        want = f"version {profile.toolchain['lean_version']},"
        if code != 0 or want not in out or profile.toolchain["lean_githash"] not in out:
            manifest.problems.append(f"stale-toolchain: lean reports {out.strip()[:120]!r}, profile pins "
                                     f"{profile.toolchain['lean_version']} {profile.toolchain['lean_githash'][:12]}")
        code, out = _run([manifest.binaries["lake"]["path"], "--version"], tool_env)
        manifest.toolchain["lake_version_string"] = out.strip()
        if code != 0 or profile.toolchain["lake_version"] not in out:
            manifest.problems.append(f"stale-toolchain: lake reports {out.strip()[:120]!r}")
        manifest.capabilities = probe_lake_capabilities(manifest.binaries["lake"]["path"], tool_env)
        for key in ("lake_check", "lake_comparator", "lake_paranoid"):
            if manifest.capabilities[key] != profile.doc["capabilities"][key]:
                manifest.problems.append(f"capability-drift: probed {key}={manifest.capabilities[key]} but profile records "
                                         f"{profile.doc['capabilities'][key]}")

    for name, spec in pinned.items():
        if name in toolchain_bins:
            continue
        path = resolve_tool(name, env)
        entry = {"path": path, "kind": "standalone", "expected": spec["sha256"]}
        if not path:
            entry["sha256"] = None
            required = any(c["name"] == name and c["required"] for c in profile.doc["checkers"]) \
                or name == profile.doc["exporter"]["executable"]
            if required:
                manifest.problems.append(f"missing-binary: {name}")
            else:
                manifest.notes.append(f"missing-binary: {name} (advisory checker; recorded as not-run)")
        else:
            entry["sha256"] = digest_file(Path(path))
            if entry["sha256"] != spec["sha256"]:
                manifest.problems.append(f"hash-mismatch: {name} {entry['sha256'][:12]} != pinned {spec['sha256'][:12]}")
        manifest.binaries[name] = entry

    for pkg in profile.doc["dependencies"]["packages"]:
        dep = resolve_dependency(pkg, env)
        if dep["problem"]:
            manifest.problems.append(dep["problem"])
        manifest.dependencies.append({k: v for k, v in dep.items() if k != "problem"})

    sandbox = profile.doc["sandbox"]
    if sandbox["mechanism"] == "landlock":
        info = landlock.probe()
    elif sandbox["mechanism"] == "windows-job":
        from ..sandbox import winjob
        info = winjob.probe()
    else:
        info = {"available": False, "abi": 0, "reason": f"unknown mechanism {sandbox['mechanism']}"}
    manifest.sandbox = {**info, "required": sandbox["required"], "min_abi": sandbox["min_abi"], "mechanism": sandbox["mechanism"]}
    if sandbox["required"] and (not info.get("available") or info.get("abi", 0) < sandbox["min_abi"]):
        manifest.problems.append(f"sandbox-unavailable: {info.get('reason') or ('%s ABI %s < %s' % (sandbox['mechanism'], info.get('abi'), sandbox['min_abi']))}")
    return manifest
