"""The Verify Gate pipeline (StandaloneBackend path).

Order, every step appending to the Evidence:

 1. resolve profile, verify digest against the protected index
 2. verify the tool manifest (versions, hashes, dependency olean digests, Lake capabilities, sandbox)
 3. snapshot the candidate; refuse artifacts; note pin files
 4. snapshot the protected specification; compare digest with the profile
 5. assemble a fresh workspace; build protected then candidate in the sandbox
 6. export the protected and the candidate module with the pinned exporter; hash; parse;
    scan the candidate for `[init]` declarations without executing them — if there are any, no driver
    imports the candidate (red team r18)
 7. in-house checks from the two exports: statement-match, definition-hole, protected-audit
 8. the remaining checkers (leanchecker replay; con-leche; external kernels; vacuity probe)
 9. audit both trust ledgers from the export + the Lean adapter (pattern-aware, declared trust recorded)
10. evaluate obligations
11. Policy.decide (Lean executable; Python pre-check for early labelling)
12. emit a content-addressed certificate
"""
from __future__ import annotations

import json
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from .. import __version__
from ..model import pattern_matches
from ..store import Store
from . import export as export_mod
from . import manifest as manifest_mod
from . import outcome, policy, profile as profile_mod, workspace
from .contract import BackendResult, truncate
from .decide import explain
from .evidence import Evidence
from .export_stream import ExportIndex
from .hashing import digest_file, digest_json
from .memgov import MemoryGovernor, default_watermarks, meminfo
from .runner import Limits, ProcessRecord, SandboxSpec, run

CORE_MODULE_PREFIXES = ("Init", "Std", "Lean", "Lake")


def _is_core(row: dict) -> bool:
    """A declaration of the pinned toolchain's own libraries: its execution boundaries are reported, not policed."""
    return str(row.get("module", "")).split(".")[0] in CORE_MODULE_PREFIXES


REPLAY_MARKER = "QED_LEAF_REPLAY"


def _progress_lines(src: Path, keep: Path | None = None) -> list[str]:
    """The `QED_LEAF_REPLAY_PROGRESS` lines a replay process appended to ``src`` (qed_leaf/Replay.lean), copied to
    ``keep`` when given; [] when the file does not exist. The last line names the module a killed process was on."""
    try:
        text = src.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if keep is not None:
        try:
            keep.write_text(text, encoding="utf-8")
        except OSError:
            pass
    return [ln for ln in text.splitlines() if ln.startswith("QED_LEAF_REPLAY_PROGRESS ")]


def _append_line(path: Path, line: str) -> None:
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _failed_state(rec: ProcessRecord | None) -> str:
    """The row state of a driver process that reported nothing: out of time or memory as such, anything else a crash.
    Never accepted, and never a rejection: no kernel judged anything."""
    if rec is None:
        return "crash"
    if rec.exit_code == 137:
        # `lake env lean`: Lake reports a child killed by SIGKILL as 137 (cluster job 16788: three replay shards the
        # node's OOM killer took, each `exit=137` with empty output). The same event as -9 one process up.
        return "oom"
    state = outcome.map_exit("leanchecker", rec.exit_code, rec.reason, {"0": "accepted"})
    return state if state in ("oom", "timeout") else "crash"


# What Lean's kernel says when it gave up rather than judged (`Lean.Kernel.Exception`, as `Lean.Replay` prints it):
# the module's check hit the process's memory limit (`lean -M`), the heartbeat limit, the recursion limit, or was
# interrupted. Lean's replay driver (qed_leaf/Replay.lean) separates these from rejections; this list is the Gate's own
# check on anything a driver still reports as rejected (the driver's text, 4.35.0 and 4.37.0-rc1: Lean/Message.lean).
KERNEL_RESOURCE_MARKERS = (("(kernel) excessive memory consumption detected", "oom"),
                           ("(kernel) deterministic timeout", "timeout"),
                           ("(kernel) deep recursion detected", "crash"),
                           ("(kernel) interrupted", "crash"))


def kernel_resource_state(message: str) -> str | None:
    """`oom`, `timeout` or `crash` when ``message`` is one of the kernel's resource exceptions, else None."""
    for marker, state in KERNEL_RESOURCE_MARKERS:
        if marker in message:
            return state
    return None


def _replay_tally(shards: list) -> dict:
    """What a list of replay processes' ``(record, report or None)`` adds up to: modules checked, constants, and the
    rejected, resource and error rows of their reports; the processes that reported nothing with their states."""
    checked = declarations = 0
    rejected, errors, resources, failed = [], [], [], []
    for i, (rec, out) in enumerate(shards):
        if not isinstance(out, dict):
            failed.append((i, _failed_state(rec)))
            continue
        checked += int(out.get("checked", 0))
        declarations += int(out.get("constants", 0))
        for row in out.get("rejected") or []:
            if not isinstance(row, dict):
                continue
            (resources if kernel_resource_state(str(row.get("error", ""))) else rejected).append(row)
        resources += [r for r in out.get("resources") or [] if isinstance(r, dict)]
        errors += [r for r in out.get("errors") or [] if isinstance(r, dict)]
    return {"checked": checked, "declarations": declarations, "rejected": rejected, "resources": resources,
            "errors": errors, "failed": failed}


def _worst_resource_state(rows: list[dict]) -> str:
    states = {kernel_resource_state(str(r.get("error", ""))) or "crash" for r in rows}
    return "oom" if "oom" in states else ("timeout" if "timeout" in states else "crash")


def replay_fallback_plan(shards: list) -> list[str]:
    """The modules a replay against the fallback view must cover: those the kernel gave up on for want of memory,
    heartbeats or stack in the processes' reports (`resources`), in report order, each once. A process that reported
    nothing contributes none: it is retried whole first (`_run_replay`), and a module the kernel rejected or could
    not load is not a candidate (a rejection stands; a load error is not a resource)."""
    seen: set[str] = set()
    plan: list[str] = []
    for row in _replay_tally(shards)["resources"]:
        module = str(row.get("module", ""))
        if module and module not in seen:
            seen.add(module)
            plan.append(module)
    return plan


def replay_verdict(expected: int, shards: list, fallback: tuple[str, list[str], list] | None = None) -> tuple[str, str, dict]:
    """The per-module replay's row from its processes' ``(record, report or None)``.

    `rejected` when Lean's kernel refused a declaration of any module, whatever else happened. Otherwise `accepted`
    only when every process reported and together they replayed all ``expected`` modules of the closure; a process
    that ran out of time or memory, crashed, or could not load a module leaves the row incomplete. A module whose
    check the kernel abandoned for want of memory, heartbeats or stack (`KERNEL_RESOURCE_MARKERS`) was not judged:
    that is `oom`, `timeout` or `crash`, never a rejection. A process killed with SIGKILL is `oom` (outcome.map_exit:
    on a node that ran short it is the OOM killer's doing).

    With ``fallback`` ``(level, modules, processes)``, the modules the kernel gave up on against the primary view
    were replayed again against the ``level`` view of their imports (`qed_leaf/Replay.lean`): the row is accepted
    when the primary processes judged everything else and the fallback processes accepted every module of the plan,
    and the facts say which modules were judged in which view. A rejection in either view rejects the row."""
    primary = _replay_tally(shards)
    checked, declarations = primary["checked"], primary["declarations"]
    rejected, resources, errors, failed = primary["rejected"], primary["resources"], primary["errors"], primary["failed"]
    facts = {"modules": expected, "checked": checked, "declarations": declarations, "rejected": rejected[:20],
             "resources": resources[:20], "errors": errors[:20], "failed_processes": [i for i, _ in failed],
             "views": {"private": checked}}
    deferred: list[str] = []
    second = None
    if fallback is not None:
        level, plan, processes = fallback
        second = _replay_tally(processes)
        deferred = [m for m in plan if m in {str(r.get("module", "")) for r in resources}]
        resources = [r for r in resources if str(r.get("module", "")) not in set(deferred)]
        rejected = rejected + second["rejected"]
        declarations += second["declarations"]
        facts.update({"declarations": declarations, "resources": resources[:20],
                      "fallback": {"level": level, "modules": plan, "checked": second["checked"],
                                   "declarations": second["declarations"], "rejected": second["rejected"][:20],
                                   "resources": second["resources"][:20], "errors": second["errors"][:20],
                                   "failed_processes": [i for i, _ in second["failed"]]}})
        facts["views"][level] = second["checked"]
    if rejected:
        first = rejected[0]
        facts["rejected"] = rejected[:20]
        return "rejected", (f"Lean's kernel rejected {len(rejected)} module(s); first {first.get('module')}: "
                            f"{str(first.get('error', ''))[:240]}"), facts
    if failed:
        states = {s for _, s in failed}
        state = "oom" if "oom" in states else ("timeout" if "timeout" in states else "crash")
        return state, f"{len(failed)} of {len(shards)} replay processes reported nothing ({state})", facts
    if resources:
        first = resources[0]
        return _worst_resource_state(resources), (f"Lean's kernel gave up on {len(resources)} module(s) without "
                                                  f"judging them; first {first.get('module')}: "
                                                  f"{str(first.get('error', ''))[:200]}"), facts
    if errors:
        return "crash", (f"{len(errors)} module(s) could not be loaded; first {errors[0].get('module')}: "
                         f"{str(errors[0].get('error', ''))[:200]}"), facts
    if second is not None:
        level, plan, processes = fallback
        if second["failed"]:
            states = {s for _, s in second["failed"]}
            state = "oom" if "oom" in states else ("timeout" if "timeout" in states else "crash")
            return state, f"{len(second['failed'])} of {len(processes)} fallback replay processes reported nothing ({state})", facts
        if second["resources"]:
            first = second["resources"][0]
            return _worst_resource_state(second["resources"]), (
                f"Lean's kernel gave up on {len(second['resources'])} module(s) against the {level} view too; first "
                f"{first.get('module')}: {str(first.get('error', ''))[:200]}"), facts
        if second["errors"]:
            return "crash", (f"{len(second['errors'])} fallback module(s) could not be loaded; first "
                             f"{second['errors'][0].get('module')}: {str(second['errors'][0].get('error', ''))[:200]}"), facts
        if second["checked"] != len(plan) or checked + second["checked"] != expected:
            return "crash", (f"the replay covered {checked} of the {expected} modules of the closure against the private "
                             f"view and {second['checked']} of the {len(plan)} fallback modules against the {level} view"), facts
        return "accepted", (f"Lean's kernel replayed {declarations} declarations of all {expected} modules: {checked} "
                            f"modules against the private view of their imports, {second['checked']} against the "
                            f"{level} view ({', '.join(plan[:6])}{', ...' if len(plan) > 6 else ''})"), facts
    if checked != expected:
        return "crash", f"the replay covered {checked} of the {expected} modules of the closure", facts
    return "accepted", f"Lean's kernel replayed {declarations} declarations of all {expected} modules", facts


def _marked_names(facts: list[dict] | None) -> list[str]:
    """The non-core declarations whose execution boundary only the Lean adapter sees, which the export index follows
    to the targets that reach them: `implemented_by`, `extern`, and a `partial def`'s opaque constant (linked to its
    code by name only). From 2026-11-28 to 2026-11-29 this left out `partial`, and red team r20 passed."""
    return sorted({row["name"] for row in facts or []
                   if (row.get("implemented_by") or row.get("extern") or row.get("partial")) and not _is_core(row)})


def _is_generated_mark(row: dict, mark: str) -> bool:
    """The `implemented_by` mark of a constructor index Lean generated (the adapter verified the pair's shape:
    `generatedCtorIdx` in Extract.lean). Only that mark: an `extern` or `unsafe` on the same row is still policed."""
    return bool(row.get("generated")) and mark.startswith("implemented_by:") and bool(row.get("implemented_by")) \
        and row["name"].endswith(".ctorIdx") and row["implemented_by"] == row["name"] + "._impl"


def _lean_marks(row: dict) -> list[str]:
    """The execution boundaries the Lean adapter reports for one declaration."""
    name, marks = row["name"], []
    if row.get("implemented_by"):
        marks.append(f"implemented_by:{name}->{row['implemented_by']}")
    if row.get("extern"):
        marks.append(f"extern:{name}")
    if row.get("unsafe"):
        marks.append(f"unsafe:{name}")
    if row.get("partial"):
        marks.append(f"partial:{name}")
    return marks
PACKAGE_ROOT = Path(__file__).resolve().parent.parent


class GateRun:
    def __init__(self, profile_path: Path, protected_root: Path, candidate_dir: Path, output_dir: Path,
                 env: dict | None = None, backend: str | None = None):
        self.profile_path = Path(profile_path)
        self.protected_root = Path(protected_root).resolve()
        self.candidate_dir = Path(candidate_dir).resolve()
        self.output_dir = Path(output_dir).resolve()
        self.env = dict(os.environ if env is None else env)
        self.invocation = uuid.uuid4().hex
        self.started = datetime.now(timezone.utc)
        self.run_dir = self.output_dir / "runs" / self.invocation
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.profile: profile_mod.Profile | None = None
        self.manifest: manifest_mod.ToolManifest | None = None
        self.evidence: Evidence | None = None
        self.limits = Limits()
        self.work: Path | None = None
        self.toolchain_bin = ""
        self.records: list[dict] = []
        self.backend_override = backend
        # independent checkers may run side by side (QEDLEAF_CHECKER_JOBS, default 1: one after another). Each can take
        # hours on a large development; the log and the evidence are written under one lock.
        self._lock = threading.RLock()
        try:
            self.checker_jobs = max(1, int(self.env.get("QEDLEAF_CHECKER_JOBS", "1")))
        except ValueError:
            self.checker_jobs = 1
        # worker threads per Lean process (LEAN_NUM_THREADS) in every sandboxed step, when QEDLEAF_LEAN_THREADS is
        # set. Lake and each `lean` it starts size their worker pools by it; left to the default (the node's 768
        # hardware threads) a build of tens of thousands of modules could not create threads (cluster job 14598:
        # Lake aborted, "failed to create thread"; capped at 256, job 14608 built all 59,233 modules). Scheduling
        # only: nothing built or checked depends on it.
        raw_threads = self.env.get("QEDLEAF_LEAN_THREADS", "")
        self.lean_threads = int(raw_threads) if raw_threads.isdigit() and 0 < int(raw_threads) <= 65536 else None
        self._candidate_export_file: Path | None = None
        self._exports: dict[str, ExportIndex] = {}         # read from disk (export_stream): no export is held in memory
        self._export_runs: dict[str, ProcessRecord] = {}
        self._marked: list[str] = []                          # non-core implemented_by/extern declarations (adapter)
        self._protected_facts: list[dict] | None = None
        self._candidate_facts: list[dict] | None = None
        # declarations of the candidate carrying an init attribute (None: the scan did not run, so no driver may
        # import the candidate either)
        self._initializers: list[dict] | None = []
        # `replay-shards` (cli): after the build, replay these (name, modules) lists one process at a time with
        # `replay_memory_mb` (else the profile's limit) and stop. A record, not a verdict: the heavy shards of a
        # development too big for one Gate run (cluster job 16788) get a node to themselves.
        self.replay_shards: list[tuple[str, list[str]]] | None = None
        self.replay_memory_mb: int | None = None
        # the view of each module's imports the kernel replays against (qed_leaf/Replay.lean): "private", every
        # body visible, as leanchecker; or "exported", what the compiler saw when it checked a `module` file
        self.replay_level: str = "private"

    # ---- helpers -----------------------------------------------------------------
    def _log(self, name: str, rec: ProcessRecord) -> None:
        with self._lock:
            self.records.append({"step": name, **rec.to_json()})
            if rec.isolation != "none":
                self.evidence.isolation = rec.isolation
            number = len(self.records)
        (self.run_dir / f"{number:02d}-{name}.log").write_text(
            "$ " + " ".join(rec.command) + f"\n# exit={rec.exit_code} reason={rec.reason} seconds={rec.seconds}"
            f" cpu={rec.cpu_seconds} attempts={rec.attempts} timeout_kind={rec.timeout_kind}\n--- stdout\n"
            + rec.stdout + "\n--- stderr\n" + rec.stderr, encoding="utf-8")

    def _spec(self, extra_ro: list[str] = (), extra_rwx: list[str] = (), env: dict | None = None) -> SandboxSpec:
        tools = sorted({str(Path(e["path"]).parent) for e in self.manifest.binaries.values()
                        if e.get("path") and e.get("kind") == "standalone"})
        # the scrubbed environment would send `IO.FS.createTempFile` to the system default (`/tmp`), which the sandbox
        # does not let a child write; `bv_decide` creates its LRAT file there before it even normalises the goal
        # (red team r22). The private temp directory lives inside the already-writable `.lake`, so nothing new opens.
        tmp = str(self.work / ".lake" / "tmp")
        base_env = {"PATH": f"{self.toolchain_bin}{os.pathsep}/usr/bin:/bin", "HOME": self.env.get("HOME", "/"),
                    "LEAN_ABORT_ON_PANIC": "1", "TMPDIR": tmp, "TMP": tmp, "TEMP": tmp}
        if self.lean_threads:
            base_env["LEAN_NUM_THREADS"] = str(self.lean_threads)
        if env:
            base_env.update(env)
        # pinned dependency trees are linked into the workspace; their digest was verified by the manifest, and they
        # stay read-only: a build that wanted to rewrite a pinned tree would be a build of something else
        deps = sorted({d[k] for d in self.manifest.dependencies for k in ("package_dir", "olean_root") if d.get(k)})
        return SandboxSpec(readable=[str(self.work), *deps, *extra_ro], writable=[str(self.work / ".lake"), *extra_rwx],
                           executable=[self.manifest.toolchain_root, *tools, "/usr/bin"], env=base_env,
                           mechanism=self.profile.doc["sandbox"]["mechanism"])

    def _result(self, checker: str, target: str, state: str, rec: ProcessRecord | None, binary: str = "",
                diagnostic: str = "", input_digest: str = "", facts: dict | None = None) -> BackendResult:
        res = BackendResult(checker=checker, target=target, state=state,
                            command=rec.command if rec else [], stdout=truncate(rec.stdout) if rec else "",
                            stderr=truncate(rec.stderr) if rec else "", exit_code=rec.exit_code if rec else None,
                            duration_seconds=rec.seconds if rec else 0.0, binary_path=binary,
                            binary_digest=digest_file(Path(binary)) if binary and Path(binary).is_file() else "",
                            profile_id=self.profile.id, profile_digest=self.profile.digest, input_digest=input_digest,
                            resources={"max_rss_kb": rec.max_rss_kb, "sandboxed": rec.sandboxed, "cpu_seconds": rec.cpu_seconds,
                                       "isolation": rec.isolation} if rec else {},
                            diagnostic=diagnostic or (rec.reason or "") if rec else diagnostic, facts=facts or {})
        with self._lock:
            self.evidence.record(res)
        return res

    def run_concurrently(self, tasks: list) -> list:
        """Run independent checker tasks, at most ``checker_jobs`` at a time (1: one after another, in order), and
        return their results in task order. Judgements that compare checkers wait for all of them (the caller's)."""
        self.evidence.invocation["checker_jobs"] = self.checker_jobs
        if self.checker_jobs <= 1 or len(tasks) <= 1:
            return [task() for task in tasks]
        with ThreadPoolExecutor(max_workers=self.checker_jobs) as pool:
            futures = [pool.submit(task) for task in tasks]
            return [f.result() for f in futures]

    def _all_targets(self, checker: str, state: str, rec: ProcessRecord | None, binary: str = "", diagnostic: str = "",
                     input_digest: str = "", facts: dict | None = None) -> None:
        for t in self.profile.target_names:
            self._result(checker, t, state, rec, binary, diagnostic, input_digest, facts)

    def _inconclusive(self, reason: str) -> None:
        self.evidence.environment_problems.append(reason)

    def _axiom_permitted(self, target: str, axiom: str) -> tuple[bool, dict | None]:
        if axiom in self.profile.doc["permitted_axioms"]:
            return True, None
        for entry in self.profile.doc.get("permitted_axiom_patterns", []):
            if pattern_matches(target, entry["pattern"], axiom):
                return True, entry
        return False, None

    # ---- pipeline ----------------------------------------------------------------
    def execute(self) -> dict:
        ev_bootstrap = Evidence(profile_id="", profile_digest="")
        self.evidence = ev_bootstrap
        try:
            self.profile = profile_mod.load(self.profile_path)
            profile_mod.verify_against_index(self.profile, self.protected_root / "index.json")
        except profile_mod.ProfileError as error:
            self._inconclusive(f"profile: {error}")
            return self._finish()
        prof = self.profile
        self.evidence = Evidence(profile_id=prof.id, profile_digest=prof.digest)
        self.evidence.environment_problems = ev_bootstrap.environment_problems
        lim = prof.doc["limits"]
        self.limits = Limits(wall_seconds=lim["wall_seconds"], memory_mb=lim["memory_mb"], output_bytes=lim["output_bytes"])

        # 2. manifest
        self.manifest = manifest_mod.build(prof, self.env)
        self.evidence.invocation["manifest"] = self.manifest.to_json()
        self.evidence.invocation["lean_threads"] = self.lean_threads
        self.evidence.toolchain_matches = not any(p.startswith(("toolchain:", "stale-toolchain", "hash-mismatch", "missing-binary",
                                                                 "unpinned-binary", "capability-drift", "dependency-"))
                                                  for p in self.manifest.problems)
        self.evidence.sandbox_ok = not any(p.startswith("sandbox-unavailable") for p in self.manifest.problems)
        self.evidence.dependencies = list(self.manifest.dependencies)
        if not self.manifest.ok:
            for p in self.manifest.problems:
                self._inconclusive(p)
            return self._finish()
        self.toolchain_bin = str(Path(self.manifest.toolchain_root, "bin"))

        # 3./4. snapshots
        spec_dir = self.protected_root / "specs" / prof.doc["protected"].get("spec", "pilot")
        try:
            protected = workspace.snapshot_protected(spec_dir)
        except (ValueError, OSError) as error:
            self._inconclusive(f"protected spec: {error}")
            return self._finish()
        self.evidence.protected_digest = protected.digest
        self.evidence.protected_digest_matches = protected.digest == prof.doc["protected"]["digest"]
        if not self.evidence.protected_digest_matches:
            self._inconclusive(f"protected spec digest {protected.digest[:12]} != profile {prof.doc['protected']['digest'][:12]}")
            return self._finish()
        try:
            candidate = workspace.inspect_candidate(self.candidate_dir, prof.doc["candidate"]["modules"],
                                                   prof.toolchain["name"], lim,
                                                   protected_modules=prof.doc["protected"]["modules"],
                                                   source_roots=prof.doc["candidate"].get("source_roots", []))
        except (ValueError, OSError) as error:
            self._inconclusive(f"candidate: {error}")
            return self._finish()
        self.evidence.candidate_source_digest = candidate.digest
        self.evidence.candidate_pins_match = candidate.pins_match
        self.evidence.invocation["candidate"] = {"refused": candidate.refused, "ignored": candidate.ignored,
                                                 "pin_notes": candidate.pin_notes, "files": sorted(candidate.files),
                                                 "source_roots": candidate.source_roots, "unnameable": candidate.unnameable}
        if candidate.unnameable:
            self._inconclusive(f"candidate ships {len(candidate.unnameable)} .lean file(s) whose path is not a Lean module "
                               f"name, so the workspace cannot carry them: {candidate.unnameable[:5]}")
            return self._finish()
        if candidate.refused:
            self._inconclusive("candidate ships refused files (build artifacts, or a file under a protected module's "
                               f"name): {candidate.refused[:5]}")
            return self._finish()
        if not candidate.pins_match:
            self._inconclusive("candidate-pin-mismatch: " + "; ".join(candidate.pin_notes))
            return self._finish()

        # 5. workspace + builds
        self.work = self.run_dir / "work"
        closure = workspace.assemble(self.work, protected, candidate, prof.doc["protected"]["modules"],
                                     dependencies=self.manifest.dependencies)
        (self.work / ".lake" / "tmp").mkdir(parents=True, exist_ok=True)
        self.evidence.import_closure_digest = digest_json(closure)
        self.evidence.invocation["import_closure"] = closure
        protected_modules = prof.doc["protected"]["modules"]
        candidate_modules = prof.doc["candidate"]["modules"]
        lake = str(Path(self.toolchain_bin, "lake"))
        lib = self.work / ".lake" / "build" / "lib" / "lean"
        rec = None
        for module in protected_modules:
            rec = run([lake, "build", module], self.work, self.limits, self._spec())
            self._log(f"build-protected-{module}", rec)
            if rec.exit_code != 0 or rec.reason:
                self._inconclusive(f"protected module {module} failed to build: {rec.reason or rec.exit_code}")
                return self._finish()
        # The candidate build runs arbitrary code with write access to `.lake` (a build needs it), so it could
        # overwrite the protected module's build output. The protected outputs are therefore digested and the
        # protected module exported *before* any candidate code runs, and the outputs are re-verified afterwards
        # (red team r14): tampering is detected, and the export it could have targeted already exists.
        for module in protected_modules:
            olean = lib / (module.replace(".", "/") + ".olean")
            if olean.is_file():
                self.evidence.olean_digests[module] = digest_file(olean)
        exporter_name = prof.doc["exporter"]["executable"]
        exporter = self.manifest.path(exporter_name)
        lean_path = os.pathsep.join([str(lib), *[d["olean_root"] for d in self.manifest.dependencies if d.get("olean_root")],
                                     str(Path(self.manifest.toolchain_root, "lib", "lean"))])
        names = list(prof.target_names)
        self._export_module(protected_modules[0], exporter_name, exporter, names, lean_path)
        self._index_export(protected_modules[0], exporter_name, exporter)
        build_state = "accepted"
        try:
            reap_every = float(self.env.get("QEDLEAF_REAP_SECONDS", "120"))
        except ValueError:
            reap_every = 120.0
        # Lake's per-module `.setup.json` is deleted once its module is built: about a terabyte otherwise for a
        # development of 59,000 modules, in a workspace that may be RAM-backed
        with workspace.SetupJsonReaper(self.work / ".lake" / "build", self.work, reap_every) as reaper:
            for module in candidate_modules:
                rec = run([lake, "build", module], self.work, self.limits, self._spec())
                self._log(f"build-candidate-{module}", rec)
                state = outcome.map_exit("lean-build", rec.exit_code, rec.reason, prof.exit_table("lean-build"))
                if state != "accepted":
                    build_state = state
                    self._all_targets("lean-build", state, rec, lake, diagnostic=f"lake build {module}: {rec.reason or rec.exit_code}")
                    break
        self.evidence.invocation["setup_json_reaped"] = {"files": reaper.files, "bytes": reaper.bytes, "refused": reaper.refused}
        if build_state == "accepted":
            self._all_targets("lean-build", "accepted", rec, lake)
        for module in candidate_modules:
            olean = lib / (module.replace(".", "/") + ".olean")
            if olean.is_file():
                self.evidence.olean_digests[module] = digest_file(olean)
        if build_state != "accepted":
            return self._finish()
        tampered = []
        for module in protected_modules:
            olean = lib / (module.replace(".", "/") + ".olean")
            if not olean.is_file() or digest_file(olean) != self.evidence.olean_digests.get(module):
                tampered.append(module)
        if tampered:
            self._inconclusive(f"protected build outputs modified during the candidate build: {tampered}")
            return self._finish()

        if self.replay_shards is not None:
            return self._replay_shards_only()

        # 6. the candidate export (the protected one was taken before the candidate build), straight to disk
        self._export_module(candidate_modules[0], exporter_name, exporter, names, lean_path)
        self._candidate_export_file = self.run_dir / f"{candidate_modules[0]}.export.ndjson"

        # 6b. initializer scan (red team r18). A candidate `initialize` block runs inside every later process that
        # imports the module through the elaborator — the adapter and vacuity drivers, whose output the Gate records
        # as evidence. The scan imports the candidate *without* loading environment extensions, so no initializer
        # runs, and lists every declaration carrying an init attribute. When there is one (or the scan could not
        # run), no driver imports the candidate: the export alone carries the logical ledger and the ledger audit
        # marks the boundary.
        # The scan imports the candidate modules but classifies by *tree*: `Solution.Helper` and every module under
        # a source root are candidate code as much as `Solution` itself (red team r24).
        self._initializers = self._run_init_scan(candidate_modules,
                                                 candidate_modules + list(prof.doc["candidate"].get("source_roots", [])))
        if self._initializers:
            self.evidence.invocation["initializers"] = self._initializers
        # 6c. adapter facts: the targets in full (module, axioms by `collectAxioms`, type_deps), and every declaration
        # of the candidate's environment with an execution boundary the export cannot show (`implemented_by`,
        # `extern`). Asking about the targets' whole closure by name does not scale (a 61.6 GB export closes over
        # 1.47 million declarations); the export index follows the marked declarations to the targets instead.
        if self._initializers == []:
            self._candidate_facts = self._run_adapter(candidate_modules, list(prof.target_names), "adapter-candidate",
                                                      scan_marks=True)
        self._protected_facts = self._run_adapter(protected_modules, list(prof.target_names), "adapter-protected")
        self._marked = _marked_names(self._candidate_facts)

        # 6d. the candidate export, read from disk: ledgers of every declaration, the marked ones followed through it
        self._index_export(candidate_modules[0], exporter_name, exporter, self._marked)
        cand_export = self._exports[candidate_modules[0]]
        prot_export = self._exports[protected_modules[0]]
        self.evidence.export_well_formed = cand_export.well_formed and prot_export.well_formed
        self.evidence.export_format_version = cand_export.format_version
        if not cand_export.well_formed:
            self._inconclusive("candidate export malformed: " + "; ".join(cand_export.errors[:3]))
        if not prot_export.well_formed:
            self._inconclusive("protected export malformed: " + "; ".join(prot_export.errors[:3]))
        for t in prof.targets:
            decl = cand_export.decls.get(t["name"])
            present = decl is not None and ((t["kind"] == "theorem" and decl.kind == "thm") or (t["kind"] == "definition" and decl.kind in ("def", "opaque")))
            if present:
                self.evidence.targets_present.append(t["name"])
            self._result("target-exists", t["name"], "accepted" if present else ("rejected" if cand_export.well_formed else "not-run"), None,
                         diagnostic="" if present else (f"{t['name']} not a {t['kind']} in the export" if cand_export.well_formed else "export unusable"))

        # 7./8. run the configured checkers through the selected backend
        from .backends.base import select as select_backend
        backend = select_backend(self, self.backend_override)
        self.evidence.invocation["backend"] = backend.name
        ok, why = backend.available(self)
        if not ok and self.backend_override:
            self._inconclusive(f"requested backend {backend.name} unavailable: {why}")
        backend.run_checkers(self)

        # 9. ledgers
        self._audit_ledgers(cand_export, candidate_modules)

        # 10. obligations
        self._obligations()
        return self._finish()

    def _export_module(self, module: str, exporter_name: str, exporter: str, names: list[str], lean_path: str) -> None:
        """Export one built module with the pinned exporter, straight to a file in the run directory: an export can be
        tens of gigabytes and never passes through memory. `_index_export` reads it."""
        path = self.run_dir / f"{module}.export.ndjson"
        rec = run([exporter, module, "--", *names], self.work, self.limits,
                  self._spec(env={"LEAN_PATH": lean_path, "LEAN_SYSROOT": self.manifest.toolchain_root}), stdout_path=path)
        self._log(f"export-{module}", rec)
        self._export_runs[module] = rec

    def _index_export(self, module: str, exporter_name: str, exporter: str, marked=()) -> None:
        """Read one export from disk in two passes (`export_stream`): its digest, its well-formedness and the ledgers
        of every declaration, following ``marked`` declarations through it. Records the exporter's state and what
        reading the export cost, as a step of its own."""
        prof = self.profile
        rec = self._export_runs[module]
        path = self.run_dir / f"{module}.export.ndjson"
        state = outcome.map_exit(exporter_name, rec.exit_code, rec.reason, prof.exit_table(exporter_name) or {"0": "accepted"})
        started = time.monotonic()
        index = ExportIndex.scan(path, prof.doc["exporter"]["format_version"], marked=marked)
        seconds = round(time.monotonic() - started, 4)
        if state != "accepted":
            index.errors.append(f"exporter {state}: {rec.reason or rec.exit_code}")
        self._exports[module] = index
        self.evidence.export_digests[module] = index.digest
        self._log(f"index-{module}", ProcessRecord(["qed_leaf.gate.export_stream", path.name], 0 if index.well_formed else 1,
                                                    None, "", "; ".join(index.errors[:3]), seconds))
        self.evidence.invocation.setdefault("exports", {})[module] = {
            "bytes": index.size, "records": index.records, "declarations": len(index.decls),
            "expressions": index.expressions, "node_visits": index.node_visits,
            "later_references": index.later_references, "unresolved_references": index.unresolved_references,
            "marked": len(marked), "seconds": seconds}
        self._result("exporter", module, state, rec, exporter, diagnostic="; ".join(index.errors[:3]),
                     input_digest=self.evidence.olean_digests.get(module, ""))

    # ---- in-house statement checks (Tier 2 #14-#16) ------------------------------------
    def _run_statement_checks(self) -> None:
        prof = self.profile
        prot_name = prof.doc["protected"]["modules"][0]
        cand_name = prof.doc["candidate"]["modules"][0]
        prot_index, cand_index = self._exports.get(prot_name), self._exports.get(cand_name)
        if prot_index is None or cand_index is None or not prot_index.well_formed or not cand_index.well_formed:
            for c in ("statement-match", "definition-hole", "protected-audit"):
                if prof.checker(c) is not None:
                    self._all_targets(c, "not-run", None, diagnostic="exports unusable")
            return
        holes = {t["name"]: bool(t.get("hole", False)) for t in prof.targets if t["kind"] == "definition"}
        prot_facts = {f["name"]: f for f in (self._protected_facts or [])}
        # what the comparison reads, and only that, read back from each export: the targets, the holes, and every
        # protected local declaration a target's statement depends on (an inductive brings its constructors)
        compared = set(prof.target_names) | set(holes)
        for name in prof.target_names:
            compared.update((prot_facts.get(name) or {}).get("type_deps", []))
        prot, cand = prot_index.project(compared), cand_index.project(compared)
        if not prot.well_formed or not cand.well_formed:
            for c in ("statement-match", "definition-hole", "protected-audit"):
                if prof.checker(c) is not None:
                    self._all_targets(c, "not-run", None, diagnostic="; ".join((prot.errors + cand.errors)[:3]))
            return
        strict = bool(prof.doc["protected"].get("strict_closure", False))
        prot_module_sorry = sorted(n for n, f in prot_facts.items()
                                   if "sorryAx" in f.get("axioms", []) and n not in prof.target_names
                                   and f.get("module") in prof.doc["protected"]["modules"])
        for t in prof.targets:
            name = t["name"]
            if prof.checker("statement-match") is not None:
                if t["kind"] == "definition":
                    ok, why = export_mod.compare_definition(prot, cand, name, holes.get(name, False))
                else:
                    ok, why = export_mod.compare_statement(prot, cand, name, t["kind"])
                self._result("statement-match", name, "accepted" if ok else "rejected", None, diagnostic=why,
                             input_digest=self.evidence.export_digests.get(cand_name, ""),
                             facts={"protected_type_hash": prot.type_hash(name), "candidate_type_hash": cand.type_hash(name)})
            if prof.checker("definition-hole") is not None:
                deps = sorted(set((prot_facts.get(name) or {}).get("type_deps", [])) | set(holes)) if prot_facts else sorted(holes)
                deps = [d for d in deps if d != name and d in prot.decls]
                rows = []
                for d in deps:
                    kind = prot.decls[d].kind
                    if kind in ("def", "opaque"):
                        ok, why = export_mod.compare_definition(prot, cand, d, holes.get(d, False))
                    elif kind == "thm":
                        ok, why = export_mod.compare_statement(prot, cand, d, "theorem")
                    else:
                        # an inductive type, a constructor, a recursor, a quotient primitive or an axiom the
                        # statement depends on: restated identically, constructors included
                        ok, why = export_mod.compare_declaration(prot, cand, d)
                    rows.append({"name": d, "ok": ok, "detail": why, "hole": holes.get(d, False)})
                state = "accepted" if all(r["ok"] for r in rows) else "rejected"
                self._result("definition-hole", name, state, None,
                             diagnostic="; ".join(f"{r['name']}: {r['detail']}" for r in rows if not r["ok"])[:500]
                             or (f"{len(rows)} protected declaration(s) restated identically" if rows else "no local dependencies"),
                             facts={"declarations": rows})
            if prof.checker("protected-audit") is not None:
                # the type ledger closes over the whole protected export: the index, never the projection
                type_axioms = prot_index.type_ledger(name) if name in prot_index.decls else []
                bad = [a for a in type_axioms if not self._axiom_permitted(name, a)[0]]
                present = name in prot.decls and prot.decls[name].kind in (("thm",) if t["kind"] == "theorem" else ("def", "opaque"))
                state = "rejected" if (bad or not present or (strict and prot_module_sorry)) else "accepted"
                diag = ("; ".join(filter(None, [f"{name} absent from the protected export" if not present else "",
                                                f"statement depends on non-permitted axioms {bad}" if bad else "",
                                                f"protected module carries sorry in {prot_module_sorry}" if (strict and prot_module_sorry) else ""]))
                        or "statement built on permitted axioms only")
                self._result("protected-audit", name, state, None, diagnostic=diag,
                             facts={"type_axioms": type_axioms, "protected_sorry_declarations": prot_module_sorry})

    # ---- external processes -----------------------------------------------------------
    def _run_leanchecker(self, candidate_modules: list[str]) -> None:
        prof = self.profile
        chk = prof.checker("leanchecker")
        if chk is None:
            return
        if chk.get("mode") == "per-module":
            return self._run_replay(chk, candidate_modules)
        binary = str(Path(self.toolchain_bin, "leanchecker"))
        lake = str(Path(self.toolchain_bin, "lake"))
        worst = "accepted"
        last = None
        for module in candidate_modules:
            rec = run([lake, "env", binary, *chk.get("args", []), module], self.work, self.limits, self._spec())
            self._log(f"leanchecker-{module}", rec)
            state = outcome.map_exit("leanchecker", rec.exit_code, rec.reason, chk["exit_codes"])
            last = rec
            if state != "accepted":
                worst = state
                break
        self._all_targets("leanchecker", worst, last, binary, input_digest=self.evidence.olean_digests.get(candidate_modules[0], ""))

    def _run_replay(self, chk: dict, candidate_modules: list[str]) -> None:
        """The `leanchecker` row in ``mode: per-module``: Lean's kernel replays every module of the candidate's import
        closure, each module's own declarations against the environment of its imports (`qed_leaf/Replay.lean`,
        `leanchecker`'s `replayFromImports`). The modules are dealt round-robin to ``jobs`` processes, each replaying
        its share one module at a time. `leanchecker --fresh` rebuilds the whole closure in one process instead: on the
        Riemann Hypothesis development (a closure of some 2.2 million constants) that reached the 1.1 TB address-space
        cap after 8 h (cluster job 14608). The from-scratch check of the closure is the export-based checkers' (con-leche).

        Each process gets the row's own `memory_mb` as its `lean -M` (else the profile's limit). A process that
        reported nothing (the node killed it, job 16788) is retried once, whole. With `fallback_level`, the modules
        the kernel gave up on against the private view of their imports, in which every imported body is visible,
        are replayed once more against that view (`exported`: the one their compiler checked them against, in which
        definitions not marked `@[expose]` are opaque; six modules of the RH development needed more than 1.25 TB in
        the first view and 6 GiB in the second, jobs 17841-17846 and 17878). The facts record which modules were
        judged in which view; the profile, pinned and digested, is what allowed the fallback."""
        jobs = max(1, int(chk.get("jobs", 1)))
        fallback_level = chk.get("fallback_level")
        limits = Limits(wall_seconds=self.limits.wall_seconds, memory_mb=int(chk.get("memory_mb") or self.limits.memory_mb),
                        output_bytes=self.limits.output_bytes)
        lean = str(Path(self.toolchain_bin, "lean"))
        lake = str(Path(self.toolchain_bin, "lake"))
        digest = self.evidence.olean_digests.get(candidate_modules[0], "")
        if not self._install_adapter("QEDLeafAdapterReplay", PACKAGE_ROOT / "Replay.lean", "replay"):
            self._all_targets("leanchecker", "crash", None, lean, diagnostic="the replay driver did not compile", input_digest=digest)
            return
        driver = self.work / "QEDLeafReplay.lean"
        driver.write_text("import Lean\nimport QEDLeafAdapterReplay\n\nqed_leaf_replay\n", encoding="utf-8")

        # The shards' memory is uneven: on the RH development most finished in a few GB while a few climbed past
        # 150-900 GB (jobs 16762, 16788). The governor pauses the heaviest shard while MemAvailable is below its low
        # watermark and, above the high one, resumes the lightest paused shard once no heavy one runs (memgov.py);
        # the schedule changes, the judgement does not. QEDLEAF_MEM_LOW_MB / QEDLEAF_MEM_HIGH_MB override the
        # defaults (a tenth of the node, twice that).
        low, high = default_watermarks(meminfo().get("MemTotal", 0), self.env)
        governor_log = self.run_dir / "replay-governor.log"
        governor = MemoryGovernor(low, high, log=lambda line: _append_line(governor_log, line))
        progress: dict[str, list[str]] = {}

        def drive(step: str, args: dict, level: str = "private") -> tuple[ProcessRecord, dict | None]:
            args_file = f"qedleaf-{step}.json"
            (self.work / args_file).write_text(json.dumps(args), encoding="utf-8")
            try:
                rec = run([lake, "env", lean, "-M", str(limits.memory_mb), driver.name], self.work, limits,
                          self._spec(env={"QEDLEAF_REPLAY_ARGS": args_file, "QEDLEAF_REPLAY_LEVEL": level,
                                          "QEDLEAF_REPLAY_PROGRESS": f".lake/{step}.progress"}),
                          on_start=lambda proc: governor.register(step, proc.pid))
            finally:
                governor.unregister(step)
            self._log(step, rec)
            # every process's progress file is kept with the run (per-module peak RSS); for a process that reported
            # nothing its last line names the module it was on when it died (job 16788: three shards killed, their
            # logs empty)
            progress[step] = _progress_lines(self.work / ".lake" / f"{step}.progress", self.run_dir / f"{step}.progress")
            lines = [ln.removeprefix(REPLAY_MARKER + "=") for ln in rec.stdout.splitlines() if ln.startswith(REPLAY_MARKER + "=")]
            if rec.exit_code != 0 or rec.reason or len(lines) != 1:
                return rec, None
            try:
                out = json.loads(lines[0])
            except json.JSONDecodeError:
                return rec, None
            return rec, out if isinstance(out, dict) else None

        rec, out = drive("replay-closure", {"closure_of": list(candidate_modules)})
        modules = out.get("closure") if out else None
        if not isinstance(modules, list) or not modules:
            self._all_targets("leanchecker", _failed_state(rec), rec, lean, diagnostic="the import closure could not be listed",
                              input_digest=digest)
            return
        shards = [modules[i::jobs] for i in range(min(jobs, len(modules)))]
        retried: list[str] = []
        fallback = None
        governor.start()
        try:
            with ThreadPoolExecutor(max_workers=len(shards)) as pool:
                results = list(pool.map(lambda i: drive(f"replay-{i:03d}", {"modules": shards[i]}), range(len(shards))))
                # a process that reported nothing was killed, not judged: once more, whole, alone with the node's
                # memory as far as the governor allows; a second silence is the row's state
                for i, (r, o) in enumerate(results):
                    if not isinstance(o, dict):
                        retried.append(f"replay-{i:03d}")
                        results[i] = drive(f"replay-{i:03d}-retry", {"modules": shards[i]})
                plan = replay_fallback_plan(results) if fallback_level else []
                if plan:
                    fshards = [plan[i::jobs] for i in range(min(jobs, len(plan)))]
                    fresults = list(pool.map(lambda i: drive(f"replay-fallback-{i:03d}", {"modules": fshards[i]}, fallback_level),
                                             range(len(fshards))))
                    fallback = (fallback_level, plan, fresults)
        finally:
            governor.stop()
        state, diagnostic, facts = replay_verdict(len(modules), results, fallback)
        last_progress = {step: lines[-1] for step, lines in progress.items()
                         if lines and step != "replay-closure" and not lines[-1].startswith("QED_LEAF_REPLAY_PROGRESS done ")}
        facts.update({"mode": "per-module", "processes": len(shards), "memory_mb": limits.memory_mb, "retried": retried,
                      "fallback_level": fallback_level, "governor": governor.facts(), "last_progress": last_progress})
        with self._lock:
            self.evidence.invocation["replay"] = facts
        self._all_targets("leanchecker", state, results[-1][0], lean, diagnostic=diagnostic, input_digest=digest, facts=facts)

    def _replay_shards_only(self) -> dict:
        """`replay-shards`: the per-module kernel replay of the given module lists, one process after another, each
        with the whole node's memory (`replay_memory_mb`). The workspace is the Gate's own build of the candidate,
        verified as in a full run; nothing else runs and no verdict is decided. What is recorded per shard: the
        process record (exit, wall, CPU, peak RSS), the driver's report, the state `replay_verdict` would give the
        shard on its own, and the last progress line, which names the module a killed shard was on. The import level
        (`replay_level`) is recorded with the summary and repeated by the driver's report."""
        lean = str(Path(self.toolchain_bin, "lean"))
        lake = str(Path(self.toolchain_bin, "lake"))
        limits = Limits(wall_seconds=self.limits.wall_seconds, memory_mb=self.replay_memory_mb or self.limits.memory_mb,
                        output_bytes=self.limits.output_bytes)
        summary: dict = {"status": "replay-shards", "memory_mb": limits.memory_mb, "import_level": self.replay_level,
                         "shards": [], "run_dir": str(self.run_dir)}
        if not self._install_adapter("QEDLeafAdapterReplay", PACKAGE_ROOT / "Replay.lean", "replay"):
            summary["error"] = "the replay driver did not compile"
            return self._record_only(summary)
        driver = self.work / "QEDLeafReplay.lean"
        driver.write_text("import Lean\nimport QEDLeafAdapterReplay\n\nqed_leaf_replay\n", encoding="utf-8")
        for name, modules in self.replay_shards:
            args_file = f"qedleaf-replay-{name}.json"
            (self.work / args_file).write_text(json.dumps({"modules": modules}), encoding="utf-8")
            rec = run([lake, "env", lean, "-M", str(limits.memory_mb), driver.name], self.work, limits,
                      self._spec(env={"QEDLEAF_REPLAY_ARGS": args_file, "QEDLEAF_REPLAY_LEVEL": self.replay_level,
                                      "QEDLEAF_REPLAY_PROGRESS": f".lake/qedleaf-replay-{name}.progress"}))
            self._log(f"replay-{name}", rec)
            progress = _progress_lines(self.work / ".lake" / f"qedleaf-replay-{name}.progress",
                                       self.run_dir / f"replay-{name}.progress")
            lines = [ln.removeprefix(REPLAY_MARKER + "=") for ln in rec.stdout.splitlines() if ln.startswith(REPLAY_MARKER + "=")]
            out = None
            if rec.exit_code == 0 and not rec.reason and len(lines) == 1:
                try:
                    parsed = json.loads(lines[0])
                    out = parsed if isinstance(parsed, dict) else None
                except json.JSONDecodeError:
                    out = None
            state, diagnostic, _facts = replay_verdict(len(modules), [(rec, out)])
            summary["shards"].append({
                "shard": name, "modules": len(modules), "state": state, "diagnostic": diagnostic,
                "exit_code": rec.exit_code, "reason": rec.reason, "seconds": rec.seconds, "cpu_seconds": rec.cpu_seconds,
                "max_rss_kb": rec.max_rss_kb, "modules_done": sum(1 for ln in progress if ln.startswith("QED_LEAF_REPLAY_PROGRESS done ")),
                "last_progress": progress[-1] if progress else "", "report": out})
            (self.run_dir / "replay-shards.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        return self._record_only(summary)

    def _record_only(self, summary: dict) -> dict:
        """Write the evidence record (process records included) without a decision or a certificate."""
        ev = self.evidence
        finished = datetime.now(timezone.utc)
        ev.invocation.update({"id": self.invocation, "started_on": self.started.isoformat(), "finished_on": finished.isoformat(),
                              "gate_version": __version__, "profile_path": str(self.profile_path), "run_dir": str(self.run_dir),
                              "process_records": self.records, "replay_shards": summary.get("shards", []),
                              "replay_import_level": summary.get("import_level")})
        ev.resources = {"wall_seconds": round((finished - self.started).total_seconds(), 3), "steps": len(self.records),
                        "max_rss_kb": max([r.get("max_rss_kb", 0) for r in self.records] or [0]),
                        "cpu_seconds": round(sum(r.get("cpu_seconds", 0) for r in self.records), 3), "retried_steps": []}
        (self.run_dir / "evidence.json").write_text(json.dumps(ev.to_json(), indent=1, sort_keys=True), encoding="utf-8")
        (self.run_dir / "replay-shards.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        summary["wall_seconds"] = ev.resources["wall_seconds"]
        return summary

    def _run_con_leche(self, export_file: Path, export_digest: str) -> None:
        prof = self.profile
        chk = prof.checker("con-leche")
        binary = self.manifest.path("con-leche")
        if not binary:
            self._all_targets("con-leche", "not-run", None, diagnostic="con-leche not provisioned")
            return
        rec = run([binary, *chk.get("args", ["--verified"]), "--jobs=2", str(export_file)], self.run_dir, self.limits,
                  SandboxSpec(readable=[str(self.run_dir)], writable=[], executable=[str(Path(binary).parent)],
                              env={"PATH": "/usr/bin:/bin", "HOME": "/"}, mechanism=prof.doc["sandbox"]["mechanism"]))
        self._log("con-leche", rec)
        state = outcome.map_exit("con-leche", rec.exit_code, rec.reason, chk["exit_codes"])
        diag = (rec.stdout + rec.stderr).strip().splitlines()[-1][:300] if (rec.stdout + rec.stderr).strip() else ""
        self._all_targets("con-leche", state, rec, binary, diagnostic=diag, input_digest=export_digest)

    @staticmethod
    def _fill(value, subst: dict[str, str]):
        """Fill the kernel placeholders in a string, or in the strings of a list/dict (config files)."""
        if isinstance(value, str):
            for key, repl in subst.items():
                value = value.replace(key, repl)
            return value
        if isinstance(value, list):
            return [GateRun._fill(v, subst) for v in value]
        if isinstance(value, dict):
            return {k: GateRun._fill(v, subst) for k, v in value.items()}
        return value

    def _kernel_subst(self, chk: dict) -> dict[str, str]:
        """The placeholders an external kernel's pinned templates may use. A kernel driven by a configuration
        file (nanoda) declares ``config``: the Gate writes it, with the placeholders filled, next to the export
        and offers its path as ``{config}``."""
        cand = self.profile.doc["candidate"]["modules"][0]
        lib = str(self.work / ".lake" / "build" / "lib" / "lean") if self.work else ""
        toolchain = self.manifest.toolchain_root if self.manifest else ""
        deps = [d["olean_root"] for d in (self.manifest.dependencies if self.manifest else []) if d.get("olean_root")]
        subst = {"{export}": str(self._candidate_export_file or ""), "{module}": cand,
                 "{lib}": lib,
                 "{toolchain}": toolchain,
                 "{work}": str(self.work or ""),
                 # the platform's search-path separator, for LEAN_PATH / PATH / LD_LIBRARY_PATH templates
                 "{pathsep}": os.pathsep,
                 # the olean roots of the pinned dependencies, and the whole search path a kernel replaying the
                 # workspace's .olean files needs: the workspace build, every pinned dependency, the toolchain.
                 # Without the dependencies such a kernel cannot load a module that imports one (first cluster
                 # rehearsal: leanchecker-paranoid exit 1 in 2.7 s on a Mathlib candidate). No empty entries.
                 "{deps}": os.pathsep.join(deps),
                 "{lean_path}": os.pathsep.join(p for p in [lib, *deps, f"{toolchain}/lib/lean" if toolchain else ""] if p)}
        if isinstance(chk.get("config"), dict):
            path = self.run_dir / f"kernel-{chk['name']}.json"
            path.write_text(json.dumps(self._fill(chk["config"], subst), indent=1), encoding="utf-8")
            subst["{config}"] = str(path)
        return subst

    def kernel_args(self, chk: dict) -> list[str]:
        """Substitute the placeholders an external kernel's pinned argument template may use."""
        return self._fill(list(chk.get("args", ["{export}"])), self._kernel_subst(chk))

    def kernel_rows(self) -> list[dict]:
        return [chk for chk in self.profile.doc["checkers"] if chk.get("role") == "kernel"]

    def _run_external_kernels(self) -> None:
        """Independent kernels replay the candidate: from the export (nanoda, con-leche style) or from the
        workspace's .olean files (lean4lean, ``cwd: work`` with ``env.LEAN_PATH``). Each is its own row, and any
        rejection of a kernel-accepted candidate is a recorded disagreement (Tier 4 #22). One after another; the
        standalone backend runs them side by side through `run_concurrently` and judges disagreements afterwards."""
        for chk in self.kernel_rows():
            self._note_kernel_disagreement(*self._run_external_kernel(chk))

    def _run_external_kernel(self, chk: dict) -> tuple[str, str, str]:
        """Run one kernel row and record its cells; returns ``(checker, state, diagnostic)`` for the disagreement
        judgement, which must wait until the replay it is compared with has run."""
        prof = self.profile
        name = chk["name"]
        binary = self.manifest.path(name)
        if not binary:
            self._all_targets(name, "not-run", None, diagnostic=f"{name} not provisioned")
            return name, "not-run", ""
        subst = self._kernel_subst(chk)
        env = {"PATH": "/usr/bin:/bin", "HOME": "/", **self._fill(dict(chk.get("env", {})), subst)}
        cwd = self.work if chk.get("cwd") == "work" and self.work else self.run_dir
        # the pinned dependency trees are readable (never writable), as for the build: the workspace only links
        # to them, and a kernel replaying its .olean files loads their modules
        deps = sorted({d[k] for d in self.manifest.dependencies for k in ("package_dir", "olean_root") if d.get(k)})
        # an advisory row is the first process the kernel kills when the node runs out of memory, so that a required
        # checker is not (cluster job 14608: the node's memory ran out with four checkers side by side)
        rec = run([binary, *self._fill(list(chk.get("args", ["{export}"])), subst)], cwd, self.limits,
                  SandboxSpec(readable=[str(self.run_dir), str(self.work), *deps], writable=[],
                              executable=[str(Path(binary).parent), self.manifest.toolchain_root],
                              env=env, mechanism=prof.doc["sandbox"]["mechanism"]),
                  oom_score_adj=None if chk.get("required") else 1000)
        self._log(f"kernel-{name}", rec)
        state = outcome.map_exit(name, rec.exit_code, rec.reason, chk["exit_codes"])
        diag = (rec.stdout + rec.stderr).strip().splitlines()[-1][:300] if (rec.stdout + rec.stderr).strip() else ""
        self._all_targets(name, state, rec, binary, diagnostic=diag,
                          input_digest=self.evidence.export_digests.get(prof.doc["candidate"]["modules"][0], ""))
        return name, state, diag

    def _note_kernel_disagreement(self, checker: str, state: str, diagnostic: str) -> None:
        """A kernel row (`role: kernel`, or `lake-paranoid`) that rejects a target the Lean kernel path accepted is
        a recorded disagreement: the policy reads the flag, so it blocks `passed` whether or not the row is required,
        and the certificate names the checker. A crash, an unsupported feature or a row that did not run is not a
        disagreement: a required row then leaves the run incomplete (inconclusive), an advisory row is recorded only."""
        if state != "rejected":
            return
        replay = "leanchecker" if self.profile.checker("leanchecker") is not None else "lean-build"
        with self._lock:
            for t in self.profile.target_names:
                if self.evidence.cell(replay, t) == "accepted":
                    self.evidence.disagreement = True
                    self.evidence.disagreements.append({"target": t, "kind": "kernel", "checker": checker, "diagnostic": diagnostic})

    def _install_adapter(self, module: str, source_file: Path, step: str) -> bool:
        """Compile a QED_LEAF adapter as its own module (it imports only `Lean`) into the workspace's library
        directory, sandboxed, before any driver imports candidate code: no notation, macro or elaborator the
        candidate declares can then change how QED_LEAF's reporting code is parsed or elaborated."""
        lib = self.work / ".lake" / "build" / "lib" / "lean"
        olean = lib / f"{module}.olean"
        if olean.is_file():
            return True
        lib.mkdir(parents=True, exist_ok=True)
        (self.work / f"{module}.lean").write_text(source_file.read_text(encoding="utf-8"), encoding="utf-8")
        lean = str(Path(self.toolchain_bin, "lean"))
        lake = str(Path(self.toolchain_bin, "lake"))
        rec = run([lake, "env", lean, "-M", str(self.limits.memory_mb), "-o", str(olean), f"{module}.lean"], self.work,
                  self.limits, self._spec())
        self._log(f"{step}-compile", rec)
        if rec.exit_code != 0 or rec.reason or not olean.is_file():
            self._inconclusive(f"{step}: adapter {module} failed to compile: {rec.reason or rec.exit_code}")
            return False
        return True

    def _lean_driver(self, driver: str, adapter: str, source_file: Path, keyword: str, modules: list[str], args: dict,
                     marker: str, step: str) -> list | dict | None:
        """Run a driver in the workspace under the sandbox and return the one ``marker=`` JSON line.

        The driver is only imports plus a bare keyword; the arguments go through ``qedleaf-args.json``, never
        through Lean syntax parsed under the candidate's notation."""
        if not self._install_adapter(adapter, source_file, step):
            return None
        (self.work / "qedleaf-args.json").write_text(json.dumps(args), encoding="utf-8")
        path = self.work / f"{driver}.lean"
        path.write_text("import Lean\nimport " + adapter + "\n" + "\n".join(f"import {m}" for m in modules) + "\n\n" + keyword + "\n",
                        encoding="utf-8")
        lean = str(Path(self.toolchain_bin, "lean"))
        lake = str(Path(self.toolchain_bin, "lake"))
        rec = run([lake, "env", lean, "-M", str(self.limits.memory_mb), "-T", "200000", path.name], self.work,
                  self.limits, self._spec())
        self._log(step, rec)
        if rec.exit_code != 0 or rec.reason:
            self._inconclusive(f"{step} failed: {rec.reason or rec.exit_code}")
            return None
        lines = [ln.removeprefix(marker + "=") for ln in rec.stdout.splitlines() if ln.startswith(marker + "=")]
        if len(lines) != 1:
            self._inconclusive(f"{step} produced no output")
            return None
        try:
            return json.loads(lines[0])
        except json.JSONDecodeError:
            self._inconclusive(f"{step} output is not JSON")
            return None

    def _run_adapter(self, modules: list[str], names: list[str], step: str = "adapter", scan_marks: bool = False) -> list[dict] | None:
        """Lean's view of ``modules`` and ``names``; with ``scan_marks`` also a short row for every declaration of the
        environment that carries `implemented_by` or `extern` (``mark_only``)."""
        facts = self._lean_driver("QEDLeafAudit" + ("Protected" if step.endswith("protected") else ""), "QEDLeafAdapterExtract",
                                  PACKAGE_ROOT / "Extract.lean", "qed_leaf_extract", modules,
                                  {"modules": list(modules), "names": list(names), "scan_marks": scan_marks},
                                  "QED_LEAF_FACTS", step)
        if facts is None:
            return None
        (self.run_dir / f"{step}.facts.json").write_text(json.dumps(facts, indent=1), encoding="utf-8")
        return facts

    def _run_init_scan(self, modules: list[str], roots: list[str] | None = None) -> list[dict] | None:
        """List the candidate's `[init]` declarations without executing any of them (the driver imports only the
        adapter; the adapter imports `modules` with `loadExts := false`). A declaration is the candidate's when its
        module is one of `roots` or lies under one (`Root.…`). None when the scan did not run."""
        rows = self._lean_driver("QEDLeafInitScan", "QEDLeafAdapterInitScan", PACKAGE_ROOT / "InitScan.lean",
                                 "qed_leaf_initscan", [], {"modules": list(modules), "roots": list(roots or modules)},
                                 "QED_LEAF_INIT", "init-scan")
        if not isinstance(rows, list):
            return None
        rows = [r for r in rows if isinstance(r, dict) and r.get("name")]
        (self.run_dir / "init-scan.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
        return rows

    def _run_vacuity_probe(self) -> None:
        prof = self.profile
        if self._initializers is None or self._initializers:
            self._all_targets("vacuity-probe", "not-run", None,
                              diagnostic="no driver imports a candidate that declares initializers (or whose initializer scan did not run)")
            return
        rows = self._lean_driver("QEDLeafVacuity", "QEDLeafAdapterVacuity", PACKAGE_ROOT / "Vacuity.lean", "qed_leaf_vacuity",
                                 prof.doc["candidate"]["modules"], {"targets": list(prof.target_names)},
                                 "QED_LEAF_VACUITY", "vacuity-probe")
        if not isinstance(rows, list):
            self._all_targets("vacuity-probe", "crash", None, diagnostic="probe did not run")
            return
        by_name = {r.get("name"): r for r in rows if isinstance(r, dict)}
        for t in prof.target_names:
            row = by_name.get(t)
            if row is None:
                self._result("vacuity-probe", t, "not-run", None, diagnostic="no probe row")
                continue
            contradictory = bool(row.get("contradictory"))
            self._result("vacuity-probe", t, "rejected" if contradictory else "accepted", None,
                         diagnostic="hypotheses prove False (vacuous statement)" if contradictory else "hypotheses consistent under bounded automation",
                         facts=row)

    def _audit_ledgers(self, exp: ExportIndex, modules: list[str]) -> None:
        prof = self.profile
        permitted_ex = set(prof.doc["permitted_execution_boundaries"])
        facts = self._candidate_facts
        if facts is None and not self._initializers:
            # the Lean adapter did not run (the initializer scan or the adapter itself failed), so the execution
            # ledger is unknown: `implemented_by` and `extern` are attributes only the adapter sees. Fail closed:
            # the required ledger-audit row stays not-run, which the policy turns into inconclusive. (A candidate
            # that *declares* initializers skips the adapter on purpose; its ledger carries them and is audited.)
            # Until 2026-11-28 this read `self._initializers is None`, which let an adapter failure after a clean
            # initializer scan through to an audit of the export alone.
            self._all_targets("ledger-audit", "not-run", None,
                              diagnostic="execution ledger unavailable: the Lean adapter did not run (initializer scan or adapter failed)")
            return
        by_name = {f["name"]: f for f in facts} if facts is not None else {}
        # the toolchain's own boundaries the export reaches: reported, not policed (one list for the release)
        core = sorted({m for row in (facts or []) if _is_core(row) and row["name"] in exp.decls for m in _lean_marks(row)})
        for t in prof.target_names:
            entry = {"logical": [], "execution": []}
            logical_export = exp.logical_ledger(t) if (exp.well_formed and t in exp.decls) else None
            logical_lean = sorted(by_name[t]["axioms"]) if t in by_name else None
            if logical_export is None and logical_lean is None:
                self._result("ledger-audit", t, "not-run", None, diagnostic="no export and no adapter facts for the target")
                continue
            if logical_export is not None and logical_lean is not None and set(logical_export) != set(logical_lean):
                self.evidence.disagreement = True
                self.evidence.disagreements.append({"target": t, "kind": "ledger", "export": logical_export, "lean": logical_lean})
                self._result("ledger-audit", t, "crash", None, diagnostic=f"export-derived axioms {logical_export} != Lean collectAxioms {logical_lean}")
                continue
            entry["logical"] = logical_export if logical_export is not None else logical_lean
            in_export = exp.well_formed and t in exp.decls
            # the export's view: `unsafe` and `partial` declarations reachable from the target
            execution = set(exp.execution_ledger(t)) if in_export else set()
            # an initializer is module-level: it runs for every consumer of the release, whichever target they use
            execution.update(f"initializer:{row['name']}" for row in (self._initializers or []))
            # Lean's view: the declarations the adapter found with `implemented_by` or `extern` (non-core), each
            # followed through the export to exactly the targets that reach it; the target's own row as well
            reached = set(exp.lean_marked(t)) if in_export else set()
            if t in by_name and not _is_core(by_name[t]):
                reached.add(t)
            generated = set()
            for name in reached:
                if name in by_name:
                    for mark in _lean_marks(by_name[name]):
                        # the constructor-index implementation Lean generates for an inductive type, verified by the
                        # adapter (`generatedCtorIdx`): reported with the core boundaries, not policed
                        (generated if _is_generated_mark(by_name[name], mark) else execution).add(mark)
            entry["execution"] = sorted(execution)
            self.evidence.ledgers[t] = entry
            bad_ax = []
            for ax in entry["logical"]:
                ok, pattern = self._axiom_permitted(t, ax)
                if not ok:
                    bad_ax.append(ax)
                elif pattern is not None:
                    self.evidence.declared_trust.append({"target": t, "axiom": ax, "pattern": pattern["pattern"], "trust": pattern["trust"]})
            bad_ex = sorted(execution - permitted_ex)
            state = "rejected" if (bad_ax or bad_ex) else "accepted"
            self._result("ledger-audit", t, state, None,
                         diagnostic=("; ".join(filter(None, [f"non-permitted axioms {bad_ax}" if bad_ax else "",
                                                             f"non-permitted execution boundaries {bad_ex}" if bad_ex else ""]))),
                         facts={"core_execution_boundaries": core, "generated_execution_boundaries": sorted(generated),
                                "export_declarations": len(exp.decls),
                                "initializers": [row["name"] for row in (self._initializers or [])],
                                "adapter_facts": facts is not None})

    def _obligations(self) -> None:
        prof = self.profile
        required = prof.required_checkers
        for t in prof.targets:
            for ob in t.get("obligations", []):
                if ob == "nonvacuous":
                    w = t["witness"]
                    ok = all(self.evidence.cell(c, w) == "accepted" for c in required)
                    detail = f"witness {w} accepted by all required checkers" if ok else f"witness {w} not accepted by every required checker"
                elif ob == "complexity":
                    b = t.get("bound_theorem", "")
                    ok = all(self.evidence.cell(c, b) == "accepted" for c in required)
                    detail = f"bound theorem {b} " + ("accepted" if ok else "not accepted")
                elif ob == "refinement":
                    r = t.get("relation_theorem", "")
                    ok = all(self.evidence.cell(c, r) == "accepted" for c in required)
                    detail = f"relation theorem {r} " + ("accepted" if ok else "not accepted")
                elif ob == "runtime":
                    entry = self.evidence.ledgers.get(t["name"])
                    ok = entry is not None and set(entry["execution"]) <= set(prof.doc["permitted_execution_boundaries"])
                    detail = "execution ledger within the approved boundary policy" if ok else "execution ledger not approved"
                else:
                    ok, detail = False, f"unknown obligation {ob}"
                self.evidence.obligations.append({"target": t["name"], "obligation": ob, "satisfied": bool(ok), "detail": detail})

    def _finish(self) -> dict:
        ev = self.evidence
        finished = datetime.now(timezone.utc)
        ev.invocation.update({"id": self.invocation, "started_on": self.started.isoformat(), "finished_on": finished.isoformat(),
                              "gate_version": __version__, "profile_path": str(self.profile_path), "run_dir": str(self.run_dir),
                              "process_records": self.records})
        ev.resources = {"wall_seconds": round((finished - self.started).total_seconds(), 3),
                        "steps": len(self.records), "max_rss_kb": max([r.get("max_rss_kb", 0) for r in self.records] or [0]),
                        "cpu_seconds": round(sum(r.get("cpu_seconds", 0) for r in self.records), 3),
                        "retried_steps": [r["step"] for r in self.records if r.get("attempts", 1) > 1]}
        ev_doc = ev.to_json()
        (self.run_dir / "evidence.json").write_text(json.dumps(ev_doc, indent=1, sort_keys=True), encoding="utf-8")
        pre = explain(self.profile.doc, ev_doc) if self.profile else {"outcome": "inconclusive", "reasons": ev.environment_problems}
        if self.profile and ev.environment_problems and pre["outcome"] == "passed":
            pre = {"outcome": "inconclusive", "reasons": list(ev.environment_problems)}
        decision = policy.decide(self.profile.doc if self.profile else None, ev_doc, self.env, self.run_dir) if self.profile else \
            {"outcome": "inconclusive", "reasons": pre["reasons"], "authority": "none", "binary_digest": ""}
        if pre["outcome"] == "passed" and decision["outcome"] != "passed":
            decision["reasons"] = list(decision.get("reasons", [])) + ["python pre-check disagreed with the Lean policy (pre-check was passed)"]
        from . import certificate as cert_mod
        if self.profile:
            statement = cert_mod.build_statement(self.profile.doc, ev_doc, decision, pre,
                                                 ev.invocation.get("manifest", {}), ev.invocation)
            signing_key = self.env.get("QEDLEAF_SIGNING_KEY")
            if signing_key and Path(signing_key).is_file():
                signing_key = Path(signing_key).read_text(encoding="utf-8").strip()
            emitted = cert_mod.emit(self.output_dir, statement, self.profile.doc, signing_key or None)
            cert_id = emitted["id"]
            effective = emitted["effective_outcome"]
            assurance = emitted["assurance"]
        else:
            certificate = {"schema": "qedleaf-certificate/2", "effective_outcome": "inconclusive",
                           "assurance": "unsigned-local", "statement": None, "envelope": None,
                           "limitations": list(ev.environment_problems), "reviewer_decision": None,
                           "created": finished.isoformat(), "decision": decision}
            cert_id = Store(self.output_dir).put("certificates", certificate)
            effective = "inconclusive"
            assurance = "unsigned-local"
        # the Gate's own refusal (artifact refused, tampering, build failure) comes first: the policy's reasons only
        # restate the flags it derived from the evidence. The summary keeps eight; the certificate has them all.
        reasons = list(ev.environment_problems) + [r for r in decision.get("reasons", []) if r not in ev.environment_problems]
        summary = {"status": effective, "certificate": cert_id, "assurance": assurance,
                   "path": str(self.output_dir / "certificates" / f"{cert_id}.json"), "run_dir": str(self.run_dir),
                   "reasons": reasons[:8], "reasons_omitted": max(0, len(reasons) - 8),
                   "authority": decision.get("authority"),
                   "isolation": ev.isolation}
        (self.run_dir / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        if self.work and self.work.exists() and not self.env.get("QEDLEAF_KEEP_WORK"):
            shutil.rmtree(self.work, ignore_errors=True)
        return summary
