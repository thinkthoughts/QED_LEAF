"""Cross-platform child-process helpers shared by the analyzer worker and the Gate runner.

Three concerns that used to be POSIX-only live here so that both call sites
behave identically on Linux, macOS and Windows:

* ``kill_tree``: kill a process and everything it spawned (process group on
  POSIX, ``taskkill /T`` on Windows);
* ``child_cpu_seconds``: CPU time actually consumed by a finished child, so a
  timeout can be classified (see below) instead of being reported as a bare
  ``"timeout"``;
* ``classify_timeout``: a wall-clock timeout is *compute-bound* when the child
  was actually running for most of the wall time (the work is intrinsically
  too slow for the limit) and *starved-or-blocked* when it was not (another
  process had the CPU, or the child was waiting on I/O). The Gate retries a
  starved timeout once; a compute-bound one is final. Both stay
  ``inconclusive`` — the classification only makes the reason honest.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time

try:  # POSIX only; absent on Windows (Tier 0 #3)
    import resource
except ImportError:  # pragma: no cover - exercised on Windows
    resource = None

IS_WINDOWS = sys.platform.startswith("win")
# below this share of wall time on the CPU a timed-out child was not computing
STARVED_CPU_SHARE = 0.5


def popen_kwargs(new_group: bool = True, address_space_mb: int | None = None) -> dict:
    """Platform-specific ``Popen`` keyword arguments for an isolated child."""
    kwargs: dict = {}
    if IS_WINDOWS:
        if new_group:
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        return kwargs

    def preexec() -> None:
        if new_group:
            os.setsid()
        if address_space_mb and resource is not None:
            limit = address_space_mb * 1024 * 1024
            try:
                resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
            except (ValueError, OSError):
                pass

    kwargs["preexec_fn"] = preexec
    return kwargs


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True)
        return
    import signal
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    except PermissionError:
        proc.kill()


def rusage_snapshot() -> tuple[float, int]:
    """(children CPU seconds so far, children max RSS in KiB) on POSIX; zeros on Windows."""
    if resource is None:
        return 0.0, 0
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime, usage.ru_maxrss


def child_cpu_seconds(proc: subprocess.Popen, before: tuple[float, int]) -> tuple[float, int]:
    """CPU seconds and max RSS (KiB) of a *finished* child.

    POSIX: difference of ``RUSAGE_CHILDREN`` before/after (the child must have
    been waited for). Windows: ``GetProcessTimes``/``GetProcessMemoryInfo`` on
    the process handle, which stay valid after exit while the handle is open.
    """
    if not IS_WINDOWS:
        after_cpu, after_rss = rusage_snapshot()
        return max(0.0, after_cpu - before[0]), after_rss
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.windll.kernel32
        psapi = ctypes.windll.psapi
        handle = wintypes.HANDLE(int(proc._handle))  # type: ignore[attr-defined]
        c, e, k, u = (wintypes.FILETIME() for _ in range(4))
        cpu = 0.0
        if kernel32.GetProcessTimes(handle, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
            to_s = lambda ft: ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7  # 100 ns units
            cpu = to_s(k) + to_s(u)

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]
        pmc = PMC(); pmc.cb = ctypes.sizeof(PMC)
        rss_kb = 0
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(pmc), pmc.cb):
            rss_kb = pmc.PeakWorkingSetSize // 1024
        return cpu, rss_kb
    except (AttributeError, OSError, ValueError):
        return 0.0, 0


def classify_timeout(cpu_seconds: float, wall_seconds: float) -> str:
    """``compute-bound`` if the child had the CPU for most of the wall time, else ``starved-or-blocked``."""
    if wall_seconds <= 0:
        return "compute-bound"
    return "compute-bound" if cpu_seconds / wall_seconds >= STARVED_CPU_SHARE else "starved-or-blocked"


def load_average() -> float | None:
    """1-minute load average where the platform provides one (POSIX); ``None`` elsewhere."""
    try:
        return round(os.getloadavg()[0], 2)
    except (AttributeError, OSError):
        return None


def wall_clock() -> float:
    return time.monotonic()
