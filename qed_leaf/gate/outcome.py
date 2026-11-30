"""Backend-specific outcome mapping.

The mapping from a process exit to a contract state is *data*: a per-checker
table pinned in the profile (``checkers[].exit_codes``) with the defaults
below for the checkers QED_LEAF knows. Any exit code absent from the table,
any timeout/OOM/crash, and any missing binary maps to a non-accepting state.

The former Comparator special case (one exit code for every failure, so its
rejections had to be recognised from free-text diagnostics) is gone: the
statement, definition and protected-spec checks are computed in-house from
the exports and report their own state directly.
"""
from __future__ import annotations

DEFAULT_EXIT_TABLES: dict[str, dict[str, str]] = {
    # toolchain-bundled replay checker (lean4checker merged as `leanchecker`)
    "leanchecker": {"0": "accepted", "1": "rejected"},
    # con-leche README: 0 success, 1 type/memory rejection, 2 unsupported
    # feature, 3 usage error
    "con-leche": {"0": "accepted", "1": "rejected", "2": "unsupported", "3": "crash"},
    # independent kernels: exit 0 accept, exit 1 reject; anything else is a crash
    "nanoda": {"0": "accepted", "1": "rejected"},
    "lean4lean": {"0": "accepted", "1": "rejected"},
    # con-ron (con-leche ported to Rust) keeps con-leche's exit codes, the Lean Kernel Arena's contract:
    # 0 accepted, 1 rejected, 2 declined (an axiom it does not recognise), 3 usage/malformed/internal
    "con-ron": {"0": "accepted", "1": "rejected", "2": "unsupported", "3": "crash"},
    # lean-inductive-models (the official kernel plus models of inductive types): the same arena contract,
    # 2 = a generation route declined an unsupported inductive
    "ind-models": {"0": "accepted", "1": "rejected", "2": "unsupported", "3": "crash"},
    # the toolchain's replay checker that re-parses the export instead of reading .olean files
    "leanchecker-paranoid": {"0": "accepted", "1": "rejected"},
    # `lake comparator --paranoid`: 0 the solution is okay, 1 a judgement against it, 2 a setup problem (no verdict)
    "lake-paranoid": {"0": "accepted", "1": "rejected", "2": "crash"},
    # exporters: only success is meaningful; failures make the export absent
    "lean4export": {"0": "accepted"},
    "leanexport": {"0": "accepted"},
    # direct `lean`/`lake build` of the candidate: nonzero = Lean rejected it
    "lean-build": {"0": "accepted", "1": "rejected"},
}

ALLOWED_TABLE_STATES = ("accepted", "rejected", "unsupported", "crash")


def map_exit(checker: str, exit_code: int | None, reason: str | None, table: dict[str, str] | None = None) -> str:
    """Map a raw process result to a contract state using the pinned table (or the default)."""
    if reason in ("timeout", "oom", "output-limit"):
        return "timeout" if reason == "timeout" else "oom"
    if reason == "missing-binary":
        return "not-run"
    if reason in ("crash", "sandbox-unavailable"):
        return "crash"
    if exit_code is None:
        return "crash"
    if exit_code < 0:
        return "oom" if exit_code == -9 else "crash"
    table = table if table is not None else DEFAULT_EXIT_TABLES.get(checker, {"0": "accepted"})
    state = table.get(str(exit_code))
    if state is None:
        return "crash"
    if state not in ALLOWED_TABLE_STATES:
        raise ValueError(f"exit table for {checker} maps {exit_code} to unknown state {state!r}")
    return state
