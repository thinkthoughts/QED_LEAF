"""``qedleaf-landrun``: a landrun-compatible Landlock launcher.

Landlock is the Linux LSM that `landrun` (the sandbox Comparator expects) is
built on. This module speaks the subset of landrun's command line that
Comparator and the Gate use, applies the ruleset to the current process with
raw syscalls, and then ``exec``s the command. It is small enough to audit and
has no dependencies beyond the Python standard library.

Security properties when the kernel supports Landlock ABI >= 4:

* filesystem: only the ``--ro/--rox/--rw/--rwx`` paths are accessible; every
  other path is denied for every handled access right;
* network: TCP ``bind``/``connect`` are denied unless ``--unrestricted-network``
  is given (Landlock cannot restrict UDP or DNS; the profile must record that);
* IPC (ABI >= 6): abstract UNIX sockets and signals are scoped to the sandbox;
* the environment is emptied except for ``--env`` keys;
* ``PR_SET_NO_NEW_PRIVS`` is set, so setuid binaries cannot escalate.

The launcher refuses to run unsandboxed: if Landlock is unavailable it exits
with status 125 and prints why, so the Gate records ``sandbox-unavailable``
and the outcome is ``inconclusive``.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import shutil
import struct
import sys

SYS_LANDLOCK_CREATE_RULESET = 444
SYS_LANDLOCK_ADD_RULE = 445
SYS_LANDLOCK_RESTRICT_SELF = 446
LANDLOCK_CREATE_RULESET_VERSION = 1
LANDLOCK_RULE_PATH_BENEATH = 1
PR_SET_NO_NEW_PRIVS = 38

FS_EXECUTE = 1 << 0
FS_WRITE_FILE = 1 << 1
FS_READ_FILE = 1 << 2
FS_READ_DIR = 1 << 3
FS_REMOVE_DIR = 1 << 4
FS_REMOVE_FILE = 1 << 5
FS_MAKE_CHAR = 1 << 6
FS_MAKE_DIR = 1 << 7
FS_MAKE_REG = 1 << 8
FS_MAKE_SOCK = 1 << 9
FS_MAKE_FIFO = 1 << 10
FS_MAKE_BLOCK = 1 << 11
FS_MAKE_SYM = 1 << 12
FS_REFER = 1 << 13        # ABI 2
FS_TRUNCATE = 1 << 14     # ABI 3
FS_IOCTL_DEV = 1 << 15    # ABI 5
NET_BIND_TCP = 1 << 0     # ABI 4
NET_CONNECT_TCP = 1 << 1  # ABI 4
SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0  # ABI 6
SCOPE_SIGNAL = 1 << 1                # ABI 6

FILE_ACCESS = FS_EXECUTE | FS_WRITE_FILE | FS_READ_FILE | FS_TRUNCATE | FS_IOCTL_DEV
EXIT_UNAVAILABLE = 125
EXIT_USAGE = 124
LIB_DIRS = ("/lib", "/lib64", "/lib32", "/usr/lib", "/usr/lib64", "/usr/lib32", "/usr/local/lib")

_libc = None


def libc() -> ctypes.CDLL:
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(ctypes.util.find_library("c") or None, use_errno=True)
        _libc.syscall.restype = ctypes.c_long
    return _libc


def fs_mask(abi: int) -> int:
    mask = (1 << 13) - 1
    if abi >= 2:
        mask |= FS_REFER
    if abi >= 3:
        mask |= FS_TRUNCATE
    if abi >= 5:
        mask |= FS_IOCTL_DEV
    return mask


def probe() -> dict:
    """Report the Landlock capability of the running kernel without applying anything."""
    if not sys.platform.startswith("linux"):
        return {"available": False, "abi": 0, "reason": f"Landlock needs Linux, not {sys.platform}"}
    try:
        abi = libc().syscall(SYS_LANDLOCK_CREATE_RULESET, None, 0, LANDLOCK_CREATE_RULESET_VERSION)
    except OSError as error:  # pragma: no cover - exotic libc
        return {"available": False, "abi": 0, "reason": f"syscall failed: {error}"}
    if abi < 0:
        errno = ctypes.get_errno()
        return {"available": False, "abi": 0, "reason": f"landlock_create_ruleset errno {errno} ({os.strerror(errno)})"}
    return {"available": abi >= 1, "abi": abi, "network_restriction": abi >= 4, "ipc_scoping": abi >= 6,
            "mechanism": "landlock", "launcher": "qedleaf-landrun"}


def _check(result: int, what: str) -> int:
    if result < 0:
        errno = ctypes.get_errno()
        raise OSError(errno, f"{what}: {os.strerror(errno)}")
    return result


def apply(rules: list[tuple[str, int]], *, restrict_network: bool = True, best_effort: bool = True) -> dict:
    """Create, populate and enforce a ruleset on the calling thread.

    ``rules`` are ``(path, allowed_fs_access)`` pairs. Returns the effective
    capability record so callers can put it in the evidence.
    """
    info = probe()
    if not info["available"]:
        raise RuntimeError(info["reason"])
    abi = info["abi"]
    handled_fs = fs_mask(abi)
    handled_net = (NET_BIND_TCP | NET_CONNECT_TCP) if (abi >= 4 and restrict_network) else 0
    scoped = (SCOPE_ABSTRACT_UNIX_SOCKET | SCOPE_SIGNAL) if abi >= 6 else 0
    if abi >= 6:
        attr = struct.pack("<QQI", handled_fs, handled_net, scoped)
    elif abi >= 4:
        attr = struct.pack("<QQ", handled_fs, handled_net)
    else:
        attr = struct.pack("<Q", handled_fs)
    buf = ctypes.create_string_buffer(attr, len(attr))
    ruleset_fd = _check(libc().syscall(SYS_LANDLOCK_CREATE_RULESET, buf, ctypes.c_size_t(len(attr)), 0),
                        "landlock_create_ruleset")
    try:
        for path, access in rules:
            access &= handled_fs
            if not os.path.exists(path):
                if best_effort:
                    continue
                raise FileNotFoundError(path)
            if not os.path.isdir(path):
                # Landlock rejects directory-only rights on a file rule (EINVAL).
                access &= FILE_ACCESS
            fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            try:
                rule = struct.pack("<Qi", access, fd)
                rule_buf = ctypes.create_string_buffer(rule, len(rule))
                _check(libc().syscall(SYS_LANDLOCK_ADD_RULE, ruleset_fd, LANDLOCK_RULE_PATH_BENEATH, rule_buf, 0),
                       f"landlock_add_rule({path})")
            finally:
                os.close(fd)
        _check(libc().prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "prctl(PR_SET_NO_NEW_PRIVS)")
        _check(libc().syscall(SYS_LANDLOCK_RESTRICT_SELF, ruleset_fd, 0), "landlock_restrict_self")
    finally:
        os.close(ruleset_fd)
    return {"mechanism": "landlock", "abi": abi, "handled_fs": handled_fs, "handled_net": handled_net,
            "scoped": scoped, "network_restricted": bool(handled_net), "rules": [[p, a] for p, a in rules]}


VALUE_FLAGS = {"--ro", "--rox", "--rw", "--rwx", "--env", "--bind-tcp", "--connect-tcp", "--log-level", "--unix"}
BOOL_FLAGS = {"--best-effort", "-ldd", "--ldd", "-add-exec", "--add-exec", "--unrestricted-network",
              "--unrestricted-filesystem", "--unrestricted-scoped", "--ignore-missing",
              "--log-disable-originating", "--log-enable-subprocesses", "--log-disable-subdomains"}
RO = FS_READ_FILE | FS_READ_DIR
ROX = RO | FS_EXECUTE


def parse(argv: list[str]) -> tuple[dict, list[str]]:
    opts: dict = {"ro": [], "rox": [], "rw": [], "rwx": [], "env": [], "network": False, "ldd": False,
                  "add_exec": False, "best_effort": False, "unrestricted_fs": False}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            i += 1
            break
        if arg in VALUE_FLAGS:
            if i + 1 >= len(argv):
                raise SystemExit(f"{arg} needs a value")
            value = argv[i + 1]
            key = arg.lstrip("-").replace("-", "_")
            if key in ("ro", "rox", "rw", "rwx"):
                opts[key].extend(v for v in value.split(",") if v)
            elif key == "env":
                opts["env"].append(value)
            # tcp/unix allowances and log level are accepted but not granted:
            # QED_LEAF never opens the network for a candidate build.
            i += 2
            continue
        if arg in BOOL_FLAGS:
            key = arg.lstrip("-").replace("-", "_")
            if key == "unrestricted_network":
                opts["network"] = True
            elif key == "unrestricted_filesystem":
                opts["unrestricted_fs"] = True
            else:
                opts[key] = True
            i += 1
            continue
        if arg.startswith("-"):
            raise SystemExit(f"unknown flag {arg}")
        break
    command = argv[i:]
    if not command:
        raise SystemExit("no command given")
    return opts, command


def build_rules(opts: dict, command: list[str]) -> list[tuple[str, int]]:
    rules: list[tuple[str, int]] = []
    for path in opts["ro"]:
        rules.append((path, RO))
    for path in opts["rox"]:
        rules.append((path, ROX))
    for path in opts["rw"]:
        rules.append((path, 0xFFFF & ~FS_EXECUTE))
    for path in opts["rwx"]:
        rules.append((path, 0xFFFF))
    if opts["ldd"]:
        for lib in LIB_DIRS:
            if os.path.isdir(lib):
                rules.append((lib, ROX))
    if opts["add_exec"]:
        exe = shutil.which(command[0]) or command[0]
        exe = os.path.realpath(exe)
        rules.append((os.path.dirname(exe), ROX))
        # elan proxies re-exec the real toolchain binary; grant its directory too
        for candidate in (shutil.which(command[0]),):
            if candidate:
                rules.append((os.path.dirname(os.path.realpath(candidate)), ROX))
    return rules


def child_env(opts: dict) -> dict[str, str]:
    env: dict[str, str] = {}
    for item in opts["env"]:
        if "=" in item:
            key, value = item.split("=", 1)
            env[key] = value
        elif item in os.environ:
            env[item] = os.environ[item]
    return env


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] in (["--help"], ["-h"]):
        print(__doc__)
        return 0
    if argv[:1] in (["--version"], ["-V"]):
        print("qedleaf-landrun (Landlock launcher, landrun-compatible flags)")
        return 0
    if argv[:1] == ["--probe"]:
        import json
        print(json.dumps(probe(), sort_keys=True))
        return 0
    try:
        opts, command = parse(argv)
    except SystemExit as error:
        print(f"qedleaf-landrun: {error}", file=sys.stderr)
        return EXIT_USAGE
    if opts["unrestricted_fs"] and opts["network"]:
        print("qedleaf-landrun: refusing to run without any restriction", file=sys.stderr)
        return EXIT_USAGE
    info = probe()
    if not info["available"]:
        print(f"qedleaf-landrun: sandbox-unavailable: {info['reason']}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    if not opts["network"] and not info.get("network_restriction"):
        print(f"qedleaf-landrun: sandbox-unavailable: Landlock ABI {info['abi']} cannot restrict the network",
              file=sys.stderr)
        return EXIT_UNAVAILABLE
    rules = [] if opts["unrestricted_fs"] else build_rules(opts, command)
    try:
        apply(rules, restrict_network=not opts["network"], best_effort=opts["best_effort"] or opts.get("ignore_missing", False))
    except (OSError, RuntimeError) as error:
        print(f"qedleaf-landrun: sandbox-unavailable: {error}", file=sys.stderr)
        return EXIT_UNAVAILABLE
    env = child_env(opts)
    exe = shutil.which(command[0], path=env.get("PATH", os.environ.get("PATH", ""))) or command[0]
    try:
        os.execve(exe, command, env)
    except OSError as error:
        print(f"qedleaf-landrun: cannot exec {command[0]}: {error}", file=sys.stderr)
        return 126
    return 0  # pragma: no cover


if __name__ == "__main__":
    raise SystemExit(main())
