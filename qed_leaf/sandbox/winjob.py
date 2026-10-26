"""``qedleaf-winjob``: a Windows job-object launcher for the Gate.

Windows has no Landlock. What a job object *can* enforce, and what this
launcher applies to the child before it executes a single instruction (the
process is created suspended, assigned to the job, then resumed):

* memory: per-process and per-job commit limits (``--memory-mb``);
* CPU: a per-job user-time limit (``--cpu-seconds``);
* lifetime: ``KILL_ON_JOB_CLOSE`` — when the launcher dies, every descendant
  dies with it, so a wall-clock kill by the runner takes the whole tree;
* UI: the child cannot touch the clipboard, desktop, display settings,
  global atoms, system parameters or user handles;
* environment: emptied except for ``--env`` keys (plus the handful of
  variables Windows itself needs to start a process).

What it **cannot** enforce, and therefore what a profile that selects it must
declare: the filesystem stays readable and writable as the user, and the
network is unrestricted. ``qed_leaf.gate.profile`` only accepts
``mechanism: windows-job`` in an *advisory* profile, and every certificate
records ``isolation: windows-job`` so nobody mistakes it for the Landlock
class. Like ``landlock.py`` it refuses to run unsandboxed: if job objects are
unavailable it exits 125 and the Gate records ``sandbox-unavailable``.
"""
from __future__ import annotations

import os
import sys

EXIT_UNAVAILABLE = 125
EXIT_USAGE = 124
BASE_ENV = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "USERPROFILE")

JOB_OBJECT_LIMIT_JOB_TIME = 0x4
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x100
JOB_OBJECT_LIMIT_JOB_MEMORY = 0x200
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_UILIMIT_ALL = 0xFF
JobObjectBasicUIRestrictions = 4
JobObjectExtendedLimitInformation = 9
CREATE_SUSPENDED = 0x4
CREATE_UNICODE_ENVIRONMENT = 0x400
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
STARTF_USESTDHANDLES = 0x100
INFINITE = 0xFFFFFFFF


def probe() -> dict:
    if not sys.platform.startswith("win"):
        return {"available": False, "mechanism": "windows-job", "reason": "not Windows"}
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return {"available": False, "mechanism": "windows-job", "reason": f"CreateJobObjectW failed: {ctypes.GetLastError()}"}
        kernel32.CloseHandle(job)
        return {"available": True, "mechanism": "windows-job", "abi": 1, "network_restriction": False,
                "filesystem_restriction": False,
                "reason": "job object: memory/CPU/lifetime/UI limits only; filesystem and network unrestricted"}
    except (AttributeError, OSError) as error:
        return {"available": False, "mechanism": "windows-job", "reason": str(error)}


def _structures():
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                                       "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    class JOBOBJECT_BASIC_UI_RESTRICTIONS(ctypes.Structure):
        _fields_ = [("UIRestrictionsClass", wintypes.DWORD)]

    class STARTUPINFOW(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                    ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                    ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                    ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                    ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD), ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]

    class PROCESS_INFORMATION(ctypes.Structure):
        _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE), ("dwProcessId", wintypes.DWORD),
                    ("dwThreadId", wintypes.DWORD)]

    return JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JOBOBJECT_BASIC_UI_RESTRICTIONS, STARTUPINFOW, PROCESS_INFORMATION


def _quote(arg: str) -> str:
    """Windows command-line quoting (the rules ``CommandLineToArgvW`` reverses)."""
    if arg and not any(c in arg for c in ' \t"'):
        return arg
    out = '"'
    backslashes = 0
    for ch in arg:
        if ch == "\\":
            backslashes += 1
            continue
        if ch == '"':
            out += "\\" * (backslashes * 2 + 1) + '"'
            backslashes = 0
            continue
        out += "\\" * backslashes + ch
        backslashes = 0
    return out + "\\" * (backslashes * 2) + '"'


def create_job(memory_mb: int, cpu_seconds: int):
    import ctypes
    kernel32 = ctypes.windll.kernel32
    EXT, UI, _, _ = _structures()
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise OSError(f"CreateJobObjectW failed: {ctypes.GetLastError()}")
    info = EXT()
    info.BasicLimitInformation.LimitFlags = (JOB_OBJECT_LIMIT_PROCESS_MEMORY | JOB_OBJECT_LIMIT_JOB_MEMORY
                                             | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION
                                             | JOB_OBJECT_LIMIT_JOB_TIME)
    info.BasicLimitInformation.PerJobUserTimeLimit = int(cpu_seconds) * 10_000_000  # 100 ns units
    info.ProcessMemoryLimit = int(memory_mb) * 1024 * 1024
    info.JobMemoryLimit = int(memory_mb) * 1024 * 1024
    if not kernel32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)):
        raise OSError(f"SetInformationJobObject(limits) failed: {ctypes.GetLastError()}")
    ui = UI()
    ui.UIRestrictionsClass = JOB_OBJECT_UILIMIT_ALL
    if not kernel32.SetInformationJobObject(job, JobObjectBasicUIRestrictions, ctypes.byref(ui), ctypes.sizeof(ui)):
        raise OSError(f"SetInformationJobObject(ui) failed: {ctypes.GetLastError()}")
    return job


def run_in_job(command: list[str], env: dict, memory_mb: int, cpu_seconds: int, cwd: str | None = None) -> int:
    """Create the child suspended, put it in a limited job, resume it, wait, return its exit code."""
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.windll.kernel32
    _, _, STARTUPINFOW, PROCESS_INFORMATION = _structures()
    job = create_job(memory_mb, cpu_seconds)
    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    si.dwFlags = STARTF_USESTDHANDLES
    si.hStdInput = kernel32.GetStdHandle(wintypes.DWORD(-10 & 0xFFFFFFFF))
    si.hStdOutput = kernel32.GetStdHandle(wintypes.DWORD(-11 & 0xFFFFFFFF))
    si.hStdError = kernel32.GetStdHandle(wintypes.DWORD(-12 & 0xFFFFFFFF))
    pi = PROCESS_INFORMATION()
    block = "".join(f"{k}={v}\0" for k, v in sorted(env.items())) + "\0"
    env_buf = ctypes.create_unicode_buffer(block, len(block) + 1)
    cmdline = " ".join(_quote(a) for a in command)
    flags = CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT
    ok = kernel32.CreateProcessW(None, cmdline, None, None, True, flags | CREATE_BREAKAWAY_FROM_JOB, env_buf, cwd,
                                 ctypes.byref(si), ctypes.byref(pi))
    if not ok:  # the launcher itself may sit in a job that forbids breakaway; retry without it
        ok = kernel32.CreateProcessW(None, cmdline, None, None, True, flags, env_buf, cwd, ctypes.byref(si), ctypes.byref(pi))
    if not ok:
        raise OSError(f"CreateProcessW failed: {ctypes.GetLastError()}")
    try:
        if not kernel32.AssignProcessToJobObject(job, pi.hProcess):
            kernel32.TerminateProcess(pi.hProcess, 1)
            raise OSError(f"AssignProcessToJobObject failed: {ctypes.GetLastError()}")
        kernel32.ResumeThread(pi.hThread)
        kernel32.WaitForSingleObject(pi.hProcess, INFINITE)
        code = wintypes.DWORD()
        kernel32.GetExitCodeProcess(pi.hProcess, ctypes.byref(code))
        return int(code.value)
    finally:
        kernel32.CloseHandle(pi.hThread)
        kernel32.CloseHandle(pi.hProcess)
        kernel32.CloseHandle(job)   # KILL_ON_JOB_CLOSE: nothing survives the launcher


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    memory_mb, cpu_seconds, env = 4096, 3600, {}
    while argv and argv[0] != "--":
        flag = argv.pop(0)
        if flag == "--memory-mb":
            memory_mb = int(argv.pop(0))
        elif flag == "--cpu-seconds":
            cpu_seconds = int(argv.pop(0))
        elif flag == "--env":
            key, _, value = argv.pop(0).partition("=")
            env[key] = value
        else:
            print(f"qedleaf-winjob: unknown option {flag}", file=sys.stderr)
            return EXIT_USAGE
    if argv and argv[0] == "--":
        argv.pop(0)
    if not argv:
        print("usage: qedleaf-winjob [--memory-mb N] [--cpu-seconds S] [--env K=V]... -- command args", file=sys.stderr)
        return EXIT_USAGE
    info = probe()
    if not info["available"]:
        print(f"sandbox-unavailable: {info['reason']}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    for key in BASE_ENV:
        if key not in env and os.environ.get(key):
            env[key] = os.environ[key]
    try:
        return run_in_job(argv, env, memory_mb, cpu_seconds)
    except OSError as error:
        print(f"sandbox-unavailable: {error}", file=sys.stderr)
        return EXIT_UNAVAILABLE


if __name__ == "__main__":
    raise SystemExit(main())
