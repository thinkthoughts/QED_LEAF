"""MemoryGovernor: keeps many replay shards from running the node out of memory.

The per-module replay deals the import closure to N Lean processes at once (`pipeline._run_replay`). Their memory
is not uniform: on the Riemann Hypothesis development most of the 128 shards finished within 90 minutes in a few GB
each, while five of them climbed past 150-300 GB on modules whose kernel check is expensive, and the node's OOM
killer took the advisory kernels running beside them (cluster job 16762, 2026-11-29).

The governor watches the node's `MemAvailable`. Below the `low` watermark it stops the running shard with the
largest resident set (SIGSTOP to its process group), one per poll, and keeps at least one shard running. Above the
`high` watermark it resumes the stopped shard with the smallest resident set (SIGCONT), one per poll, and only while
no heavy shard (one that was paused before, or holds more than the low watermark) is running: light shards first,
then the heavy ones one at a time, smallest first. The first policy (pause the smallest, resume the largest) locked
cluster job 16788: a stopped process keeps its memory, so parking the light shards freed nothing while the heavy
ones grew until the node ran out; the policy here is the one the operator then applied by hand. A stopped process
makes no progress, so this trades the shards' concurrency for the node's survival and nothing else: no process is
killed, no check is skipped, and what the kernel judges does not depend on the schedule. The pauses, their
durations and every minute spent under pressure go into the evidence.

Linux only (`/proc/meminfo`, `/proc/<pid>/stat`); anywhere else the governor is inert and says so in its facts.
"""
from __future__ import annotations

import os
import signal
import sys
import threading
import time
from typing import Callable

IS_LINUX = sys.platform.startswith("linux")
# POSIX numbers; absent from Windows' signal module, where the governor is inert anyway
SIGSTOP = getattr(signal, "SIGSTOP", 19)
SIGCONT = getattr(signal, "SIGCONT", 18)
GIB = 1 << 30
MIB = 1 << 20


def meminfo(path: str = "/proc/meminfo") -> dict[str, int]:
    """`MemTotal`, `MemAvailable` and the rest of /proc/meminfo, in bytes; {} when unreadable."""
    out: dict[str, int] = {}
    try:
        with open(path, encoding="ascii", errors="replace") as handle:
            for line in handle:
                key, _, rest = line.partition(":")
                parts = rest.split()
                if parts and parts[0].isdigit():
                    out[key.strip()] = int(parts[0]) * (1024 if len(parts) > 1 and parts[1] == "kB" else 1)
    except OSError:
        return {}
    return out


def group_rss_bytes(pgids: list[int], proc: str = "/proc") -> dict[int, int]:
    """Resident memory of every process in each process group of ``pgids``, one pass over /proc (the sandbox
    launcher, Lake and the Lean process of one shard share a group: the runner starts each step with `setsid`)."""
    try:
        page = os.sysconf("SC_PAGE_SIZE")
    except (ValueError, OSError, AttributeError):
        page = 4096
    wanted = set(pgids)
    totals = {pgid: 0 for pgid in pgids}
    try:
        entries = os.listdir(proc)
    except OSError:
        return totals
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"{proc}/{entry}/stat", encoding="ascii", errors="replace") as handle:
                stat = handle.read()
            # the command name is in parentheses and may contain spaces: split after the last ')'
            fields = stat[stat.rfind(")") + 2:].split()
            pgid = int(fields[2])                      # state pid ppid pgrp ...: fields[0] is the state
            if pgid not in wanted:
                continue
            with open(f"{proc}/{entry}/statm", encoding="ascii", errors="replace") as handle:
                totals[pgid] += int(handle.read().split()[1]) * page
        except (OSError, ValueError, IndexError):
            continue
    return totals


def default_watermarks(total_bytes: int, env: dict | None = None) -> tuple[int, int]:
    """(low, high) in bytes: `QEDLEAF_MEM_LOW_MB` / `QEDLEAF_MEM_HIGH_MB`, else a tenth of the node's memory (at least
    4 GiB) and twice that. A tenth of a 1.5 TB node is 150 GB, a comfortable margin over the 5-25 GB a shard grew
    between two polls on job 16762."""
    env = env or {}

    def read(key: str) -> int | None:
        raw = str(env.get(key, "")).strip()
        return int(raw) * MIB if raw.isdigit() and int(raw) > 0 else None

    low = read("QEDLEAF_MEM_LOW_MB")
    high = read("QEDLEAF_MEM_HIGH_MB")
    if low is None:
        low = max(total_bytes // 10, 4 * GIB)
    if high is None or high <= low:
        high = 2 * low
    return low, high


class MemoryGovernor:
    def __init__(self, low_bytes: int, high_bytes: int, poll_seconds: float = 5.0,
                 available: Callable[[], int | None] | None = None,
                 rss: Callable[[list[int]], dict[int, int]] | None = None,
                 signal_group: Callable[[int, int], None] | None = None, log: Callable[[str], None] | None = None,
                 enabled: bool | None = None, clock: Callable[[], float] = time.monotonic):
        self.low, self.high, self.poll = int(low_bytes), int(high_bytes), float(poll_seconds)
        self.enabled = IS_LINUX if enabled is None else enabled
        self._available = available or (lambda: meminfo().get("MemAvailable"))
        self._rss = rss or group_rss_bytes
        self._signal = signal_group or (lambda pgid, sig: os.killpg(pgid, sig))
        self._log = log or (lambda msg: None)
        self._clock = clock
        self._lock = threading.Lock()
        self._shards: dict[str, dict] = {}          # name -> {"pgid", "paused_since", "paused", "pauses"}
        self._history: dict[str, dict] = {}         # finished shards that were paused at least once
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.pauses = 0
        self.paused_seconds = 0.0
        self.pressure_seconds = 0.0
        self.last_pressure: float | None = None
        self.min_available: int | None = None
        self.events: list[str] = []

    # ---- registration ------------------------------------------------------------
    def register(self, name: str, pgid: int) -> None:
        with self._lock:
            self._shards[name] = {"pgid": int(pgid), "paused_since": None, "paused": 0.0, "pauses": 0}

    def unregister(self, name: str) -> None:
        with self._lock:
            shard = self._shards.get(name)
        if shard and shard["paused_since"] is not None:      # never leave a process stopped
            self._resume(name, shard)
        with self._lock:
            shard = self._shards.pop(name, None)
            if shard and shard["pauses"]:
                self._history[name] = {"pauses": shard["pauses"], "paused_seconds": round(shard["paused"], 1)}

    # ---- the loop ----------------------------------------------------------------
    def start(self) -> None:
        if not self.enabled or self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="qedleaf-memory-governor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(1.0, 3 * self.poll))
            self._thread = None
        with self._lock:
            paused = [(n, s) for n, s in self._shards.items() if s["paused_since"] is not None]
        for name, shard in paused:
            self._resume(name, shard)

    def _run(self) -> None:
        while not self._stop.wait(self.poll):
            try:
                self.tick()
            except Exception as error:                 # a governor failure must never take the replay down
                self._note(f"governor error: {error!r}")

    def tick(self) -> None:
        """One observation and at most one action."""
        available = self._available()
        if available is None:
            return
        self.min_available = available if self.min_available is None else min(self.min_available, available)
        with self._lock:
            shards = {n: dict(s) for n, s in self._shards.items()}
        running = [n for n, s in shards.items() if s["paused_since"] is None]
        paused = [n for n, s in shards.items() if s["paused_since"] is not None]
        if available < self.low:
            self.pressure_seconds += self.poll
            self.last_pressure = self._clock()
            if len(running) > 1:
                # the heaviest running shard is the one whose growth threatens the node; parked, it holds what it
                # has while the light ones finish and give their memory back
                rss = self._rss([shards[n]["pgid"] for n in running])
                sizes = {n: rss.get(shards[n]["pgid"], 0) for n in running}
                victim = max(running, key=lambda n: (sizes[n], n))
                self._pause(victim, available, sizes[victim])
            elif running:
                self._note(f"available {available // MIB} MB below {self.low // MIB} MB with one shard running: nothing to pause")
        elif available > self.high and paused:
            rss = self._rss([shards[n]["pgid"] for n in running + paused])
            sizes = {n: rss.get(shards[n]["pgid"], 0) for n in running + paused}
            # one heavy shard at a time: a paused shard is heavy by record, a running one by size
            heavy_running = [n for n in running if shards[n]["pauses"] or sizes[n] >= self.low]
            if heavy_running:
                return
            pick = min(paused, key=lambda n: (sizes[n], n))
            with self._lock:
                shard = self._shards.get(pick)
            if shard is not None:
                self._resume(pick, shard, available)

    # ---- actions -----------------------------------------------------------------
    def _pause(self, name: str, available: int, rss: int) -> None:
        with self._lock:
            shard = self._shards.get(name)
            if shard is None or shard["paused_since"] is not None:
                return
            try:
                self._signal(shard["pgid"], SIGSTOP)
            except (ProcessLookupError, PermissionError, OSError) as error:
                self._note(f"could not stop {name}: {error!r}")
                return
            shard["paused_since"] = self._clock()
            shard["pauses"] += 1
            self.pauses += 1
        self._note(f"paused {name} ({rss // MIB} MB resident): {available // MIB} MB available, below {self.low // MIB} MB")

    def _resume(self, name: str, shard: dict, available: int | None = None) -> None:
        with self._lock:
            live = self._shards.get(name, shard)
            since = live["paused_since"]
            if since is None:
                return
            try:
                self._signal(live["pgid"], SIGCONT)
            except (ProcessLookupError, PermissionError, OSError) as error:
                self._note(f"could not resume {name}: {error!r}")
            held = self._clock() - since
            live["paused_since"] = None
            live["paused"] += held
            self.paused_seconds += held
        why = f"{available // MIB} MB available, above {self.high // MIB} MB" if available is not None else "the governor is winding down"
        self._note(f"resumed {name} after {held:.0f} s: {why}")

    def _note(self, message: str) -> None:
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {message}"
        if len(self.events) < 500:
            self.events.append(line)
        self._log(line)

    # ---- for the evidence --------------------------------------------------------
    def facts(self) -> dict:
        with self._lock:
            per_shard = dict(self._history)
            per_shard.update({n: {"pauses": s["pauses"], "paused_seconds": round(s["paused"], 1)}
                              for n, s in self._shards.items() if s["pauses"]})
        return {"enabled": self.enabled, "low_mb": self.low // MIB, "high_mb": self.high // MIB,
                "poll_seconds": self.poll, "pauses": self.pauses, "paused_seconds": round(self.paused_seconds, 1),
                "pressure_seconds": round(self.pressure_seconds, 1),
                "min_available_mb": None if self.min_available is None else self.min_available // MIB,
                "per_shard": per_shard, "events": self.events[-50:]}
