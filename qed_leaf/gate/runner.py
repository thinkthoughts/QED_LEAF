"""Sandboxed process execution for the Gate.

Every process that touches candidate code runs through a sandbox launcher:
``qedleaf-landrun`` (Landlock) on Linux with the same rule set Comparator
used — the whole filesystem read-only, ``/dev`` writable, the workspace
readable, ``.lake`` writable, the toolchain and tool directories executable,
TCP denied — or ``qedleaf-winjob`` (a Windows job object) where a profile
explicitly accepts that weaker, advisory-only isolation class. Wall-clock,
output-size and address-space limits come from the profile. The result is a
raw process record that ``outcome.map_exit`` turns into a contract state.

A wall-clock timeout is classified (``compute-bound`` vs
``starved-or-blocked``) from the CPU time the child actually got, and a
starved timeout is retried once; see ``qed_leaf.proc``.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from .. import proc as procutil
from ..sandbox import landlock

LAUNCHER = [sys.executable, "-m", "qed_leaf.sandbox.landlock"]
WIN_LAUNCHER = [sys.executable, "-m", "qed_leaf.sandbox.winjob"]
MECHANISMS = ("landlock", "windows-job")


@dataclass
class Limits:
    wall_seconds: float = 600
    memory_mb: int = 4096
    output_bytes: int = 16 * 1024 * 1024
    retries_on_starved_timeout: int = 1


@dataclass
class SandboxSpec:
    readable: list[str] = field(default_factory=list)
    writable: list[str] = field(default_factory=list)
    executable: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    network: bool = False
    mechanism: str = "landlock"


@dataclass
class ProcessRecord:
    command: list[str]
    exit_code: int | None
    reason: str | None
    stdout: str
    stderr: str
    seconds: float
    max_rss_kb: int = 0
    sandboxed: bool = False
    cpu_seconds: float = 0.0
    timeout_kind: str | None = None
    attempts: int = 1
    isolation: str = "none"
    stdout_bytes: int = 0          # with run(stdout_path=…): the size of the file stdout went to (never read back)

    def to_json(self) -> dict:
        return {"command": self.command, "exit_code": self.exit_code, "reason": self.reason, "seconds": self.seconds,
                "max_rss_kb": self.max_rss_kb, "sandboxed": self.sandboxed, "cpu_seconds": self.cpu_seconds,
                "timeout_kind": self.timeout_kind, "attempts": self.attempts, "isolation": self.isolation,
                "stdout_bytes": self.stdout_bytes}


def launcher_args(spec: SandboxSpec) -> list[str]:
    args = ["--best-effort", "--ro", "/", "--rw", "/dev", "-ldd", "-add-exec"]
    for key, value in spec.env.items():
        args += ["--env", f"{key}={value}"]
    for path in spec.readable:
        args += ["--ro", path]
    for path in spec.writable:
        args += ["--rwx", path]
    for path in spec.executable:
        args += ["--rox", path]
    if spec.network:
        args.append("--unrestricted-network")
    return args


def winjob_args(spec: SandboxSpec, limits: Limits) -> list[str]:
    args = ["--memory-mb", str(limits.memory_mb), "--cpu-seconds", str(int(limits.wall_seconds) * 2)]
    for key, value in spec.env.items():
        args += ["--env", f"{key}={value}"]
    return args + ["--"]


def _sandbox_prefix(spec: SandboxSpec, limits: Limits) -> tuple[list[str] | None, str | None, str]:
    """Return (launcher argv prefix, unavailability reason, isolation class)."""
    if spec.mechanism == "landlock":
        info = landlock.probe()
        if not info.get("available") or not info.get("network_restriction"):
            return None, str(info.get("reason", "Landlock too old")), "none"
        return LAUNCHER + launcher_args(spec), None, "landlock"
    if spec.mechanism == "windows-job":
        from ..sandbox import winjob
        info = winjob.probe()
        if not info.get("available"):
            return None, str(info.get("reason", "job objects unavailable")), "none"
        return WIN_LAUNCHER + winjob_args(spec, limits), None, "windows-job"
    return None, f"unknown sandbox mechanism {spec.mechanism!r}", "none"


def run(command: list[str], cwd: Path, limits: Limits, spec: SandboxSpec | None, stdin_bytes: bytes | None = None,
        sandbox_required: bool = True, stdout_path: Path | None = None, oom_score_adj: int | None = None,
        on_start=None) -> ProcessRecord:
    """Run ``command`` (sandboxed unless ``spec`` is None and sandboxing is not required).

    With ``stdout_path`` the child's standard output goes straight to that file, still bounded by
    ``limits.output_bytes``, and is not read back: the record's ``stdout`` is empty and ``stdout_bytes`` its size.
    An export of tens of gigabytes must never pass through memory.

    ``oom_score_adj`` (Linux) makes the child, and everything it starts, the kernel's first choice (1000) when the
    node runs out of memory: an advisory checker is sacrificed before a required one.

    ``on_start(proc)`` is called with the `Popen` once the child exists (its pid is also its process group: the
    memory governor pauses and resumes a replay shard by it)."""
    if spec is None and sandbox_required:
        return ProcessRecord(command, None, "sandbox-unavailable", "", "sandbox spec missing for a sandboxed step", 0.0)
    isolation = "none"
    if spec is not None:
        prefix, why, isolation = _sandbox_prefix(spec, limits)
        if prefix is None:
            return ProcessRecord(command, None, "sandbox-unavailable", "", why or "sandbox unavailable", 0.0)
        full = prefix + command
        env = {"PATH": spec.env.get("PATH", os.environ.get("PATH", "")), "PYTHONPATH": os.environ.get("PYTHONPATH", ""),
               "HOME": spec.env.get("HOME", os.environ.get("HOME", "/"))}
        if procutil.IS_WINDOWS:
            for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "USERPROFILE", "PATHEXT", "COMSPEC"):
                if os.environ.get(key):
                    env[key] = os.environ[key]
        # the launcher itself needs to import qed_leaf; make sure the package root is importable
        pkg_root = str(Path(__file__).resolve().parent.parent.parent)
        env["PYTHONPATH"] = pkg_root + (os.pathsep + env["PYTHONPATH"] if env["PYTHONPATH"] else "")
    else:
        full = command
        env = dict(os.environ)

    attempts = 0
    record = None
    while True:
        attempts += 1
        record = _run_once(command, full, cwd, limits, env, stdin_bytes, spec is not None, isolation, stdout_path,
                           oom_score_adj, on_start)
        record.attempts = attempts
        if record.reason == "timeout" and record.timeout_kind == "starved-or-blocked" \
                and attempts <= limits.retries_on_starved_timeout:
            continue
        return record


def _run_once(command: list[str], full: list[str], cwd: Path, limits: Limits, env: dict, stdin_bytes: bytes | None,
              sandboxed: bool, isolation: str, stdout_path: Path | None = None, oom_score_adj: int | None = None,
              on_start=None) -> ProcessRecord:
    started = time.monotonic()
    before = procutil.rusage_snapshot()
    stdout_bytes = 0
    out_file = open(stdout_path, "w+b") if stdout_path is not None else tempfile.TemporaryFile()
    with out_file as out, tempfile.TemporaryFile() as err:
        try:
            proc = procutil.ChildPopen(full, cwd=str(cwd), env=env, stdout=out, stderr=err,
                                       stdin=subprocess.PIPE if stdin_bytes is not None else subprocess.DEVNULL,
                                       **procutil.popen_kwargs(new_group=True, address_space_mb=limits.memory_mb * 3,
                                                             oom_score_adj=oom_score_adj))
        except OSError as error:
            return ProcessRecord(command, None, "missing-binary", "", str(error), 0.0, sandboxed=sandboxed, isolation=isolation)
        if on_start is not None:
            try:
                on_start(proc)
            except Exception:                        # observers never take a step down
                pass
        if stdin_bytes is not None:
            try:
                proc.stdin.write(stdin_bytes)
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        reason = None
        while proc.poll() is None:
            if time.monotonic() - started > limits.wall_seconds:
                reason = "timeout"
            elif os.fstat(out.fileno()).st_size > limits.output_bytes or os.fstat(err.fileno()).st_size > limits.output_bytes:
                reason = "output-limit"
            if reason:
                procutil.kill_tree(proc)
                break
            time.sleep(0.02)
        proc.wait()
        cpu, rss = procutil.child_cpu_seconds(proc, before)
        err.seek(0)
        if stdout_path is not None:
            out.flush()
            stdout_bytes = os.fstat(out.fileno()).st_size
            stdout = ""
        else:
            out.seek(0)
            stdout = out.read(limits.output_bytes + 1).decode("utf-8", errors="replace")
        stderr = err.read(limits.output_bytes + 1).decode("utf-8", errors="replace")
    seconds = round(time.monotonic() - started, 4)
    code = proc.returncode
    sigkill = 9
    if reason is None and code is not None and code < 0 and code != -sigkill:
        reason = "crash"
    if reason is None and "sandbox-unavailable" in stderr[:4000] and code == landlock.EXIT_UNAVAILABLE:
        reason = "sandbox-unavailable"
    if reason is None and ("out of memory" in stderr.lower() or "excessive memory consumption" in (stdout + stderr)
                           or "std::bad_alloc" in stderr) and code not in (0,):
        reason = "oom"
    kind = procutil.classify_timeout(cpu, seconds) if reason == "timeout" else None
    return ProcessRecord(command, code, reason, stdout, stderr, seconds, max_rss_kb=rss, sandboxed=sandboxed,
                         cpu_seconds=round(cpu, 4), timeout_kind=kind, isolation=isolation, stdout_bytes=stdout_bytes)
