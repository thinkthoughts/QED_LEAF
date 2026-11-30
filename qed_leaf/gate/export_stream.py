"""Streaming analysis of a lean4export NDJSON export of any size (format 3.1.0).

`export.parse` holds the whole stream in memory, which suits the exports of small developments and is impossible
for large ones: the Riemann Hypothesis development's export is 61.6 GB, with 1,468,418 declarations and about a
billion expression records. `ExportIndex` reads the file from disk, line by line, and keeps only compact state.

**Pass 1 (`ExportIndex.scan`)** validates the stream as `parse` does and digests it. It records every declaration,
and stores the expressions compactly: three child indices and the one constant a node names, in flat arrays.

**The analysis** then walks the declarations in stream order. Each one collects the constants its expressions name
(its own type, value and recursor rules, through every subexpression), and gets its *summary*: what it reaches.
That is its own marks plus the summaries of the declarations it names:
- the axioms;
- the execution boundaries: `unsafe`, `partial`, an `opaque` that may be a `partial def`, and the declarations the
  Lean adapter reported with `implemented_by` or `extern` (``marked``).

Summaries are small interned sets. Declarations come in dependency order (measured on a 54,691-declaration Mathlib
export: 1,283,516 references to earlier declarations, 2 to later ones), so one walk suffices. The few references to
later declarations (an inductive block's members, an unsafe definition naming itself) are resolved by a fixpoint.
The declarations' expression graphs overlap little: the walk visits about twice as many nodes as the export holds.
The three ledgers of `Export` (logical, type-only, execution) follow with the same semantics.

**Pass 2 (`ExportIndex.project`)** reads the stream again and materialises, as an ordinary `Export`, only the
declarations the statement checks compare and the expressions they reach. The canonical comparison is therefore
the same code as for small exports.

The stream must be in order: expression indices dense and increasing, and every child before its parent. A stream
that is not is malformed (the Gate is then inconclusive), never silently mis-read.
"""
from __future__ import annotations

import hashlib
import json
import re
from array import array
from pathlib import Path

from .export import DECL_KINDS, FORMAT_KEY, Decl, Export, decl_records, expr_record

NONE = 0xFFFFFFFF
# a summary element is (name index << 3) | tag
AXIOM, UNSAFE, PARTIAL, OPAQUE, LEAN_MARK = range(5)
_IE = re.compile(rb'"ie":(\d+)')
MAX_ERRORS = 20


class _Names:
    """`Export.names` over a dense list: `get` with a default, indexing, membership."""

    def __init__(self, names: list[str]):
        self._names = names

    def get(self, idx, default=None):
        return self._names[idx] if isinstance(idx, int) and 0 <= idx < len(self._names) else default

    def __getitem__(self, idx):
        return self._names[idx]

    def __contains__(self, idx):
        return isinstance(idx, int) and 0 <= idx < len(self._names)


class ExportIndex:
    """The Gate's view of an export too large to hold: ledgers from pass 1 and the analysis, statement material from
    pass 2."""

    def __init__(self, path: Path, marked=()):
        self.path = Path(path)
        self.format_version = self.lean_version = self.lean_githash = self.exporter = ""
        self.errors: list[str] = []
        self.records = 0
        self.digest = ""
        self.size = 0
        self.names: list[str] = [""]
        self.levels: dict[int, tuple] = {0: ("zero",)}
        self.decls: dict[str, Decl] = {}
        self.ctors: dict[str, list[str]] = {}
        self.unresolved_references = 0          # names referenced, never declared (Export.closure skips them too)
        self.later_references = 0               # references to a declaration later in the stream (resolved)
        self.node_visits = 0                    # the analysis' cost, for the record
        self._marked_names = set(marked)
        self._marked_ids: set[int] = set()
        self._decl_id: dict[str, int] = {}
        self._order: list[tuple[int, Decl]] = []
        self._k0, self._k1, self._k2, self._kname = array("I"), array("I"), array("I"), array("I")
        self._stamp: array | None = None
        self._next_stamp = 0
        self._sets: list[frozenset] = [frozenset()]
        self._set_ids: dict[frozenset, int] = {frozenset(): 0}
        self._union_memo: dict[tuple[int, int], int] = {}
        self._summary: dict[int, int] = {}      # declaration name index -> summary set id
        self._broken = False                    # out of order: later records cannot be read faithfully

    # ---- pass 1 ---------------------------------------------------------------------------------
    @classmethod
    def scan(cls, path: Path, expected_format: str | None = None, marked=()) -> "ExportIndex":
        index = cls(path, marked)
        index._pass1(expected_format)
        index._analyse()
        return index

    @property
    def well_formed(self) -> bool:
        return not self.errors and bool(self.format_version) and self.records > 0

    @property
    def expressions(self) -> int:
        return len(self._kname)

    def _error(self, message: str) -> None:
        if len(self.errors) < MAX_ERRORS:
            self.errors.append(message)

    def _pass1(self, expected_format: str | None) -> None:
        digest = hashlib.sha256()
        first = True
        loads = json.loads
        with open(self.path, "rb") as stream:
            for lineno, raw in enumerate(stream, 1):
                digest.update(raw)
                self.size += len(raw)
                if self._broken or len(self.errors) >= MAX_ERRORS:
                    continue                                  # keep digesting; stop interpreting
                try:
                    rec = loads(raw)
                except ValueError as error:
                    if raw.strip():
                        self._error(f"line {lineno}: invalid JSON ({error})")
                    continue
                if not isinstance(rec, dict):
                    self._error(f"line {lineno}: record is not an object")
                    continue
                self.records += 1
                if "ie" in rec:
                    self._expr(lineno, rec)
                elif "in" in rec:
                    self._name(lineno, rec)
                elif "il" in rec:
                    self._level(lineno, rec)
                elif "meta" in rec:
                    meta = rec["meta"]
                    self.format_version = str(meta.get(FORMAT_KEY, {}).get("version", ""))
                    self.lean_version = str(meta.get("lean", {}).get("version", ""))
                    self.lean_githash = str(meta.get("lean", {}).get("githash", ""))
                    self.exporter = str(meta.get("exporter", {}).get("name", ""))
                    if not first:
                        self._error(f"line {lineno}: meta header is not the first record")
                else:
                    self._decl(lineno, rec)
                first = False
        self.digest = digest.hexdigest()
        if self.size == 0:
            self.errors.append("empty export")
        elif not self.format_version:
            self.errors.append("missing meta header")
        if expected_format is not None and self.format_version and self.format_version != expected_format:
            self.errors.append(f"format version {self.format_version!r} != pinned {expected_format!r}")

    def _name(self, lineno: int, rec: dict) -> None:
        idx = rec["in"]
        if "str" in rec:
            pre, part = rec["str"]["pre"], rec["str"]["str"]
        elif "num" in rec:
            pre, part = rec["num"]["pre"], str(rec["num"]["i"])
        else:
            self._error(f"line {lineno}: unknown name record")
            return
        if idx < len(self.names):
            self._error(f"line {lineno}: name index {idx} defined twice")
            return
        while len(self.names) < idx:                          # tolerate a gap: an unused index reads as unknown
            self.names.append(f"?{len(self.names)}")
        prefix = self.names[pre] if 0 <= pre < len(self.names) else f"?{pre}"
        full = (prefix + "." if prefix else "") + part
        self.names.append(full)
        if full in self._marked_names:
            self._marked_ids.add(idx)

    def _level(self, lineno: int, rec: dict) -> None:
        idx = rec["il"]
        if "succ" in rec:
            self.levels[idx] = ("succ", rec["succ"])
        elif "max" in rec:
            self.levels[idx] = ("max", rec["max"][0], rec["max"][1])
        elif "imax" in rec:
            self.levels[idx] = ("imax", rec["imax"][0], rec["imax"][1])
        elif "param" in rec:
            self.levels[idx] = ("param", rec["param"])
        elif "zero" in rec:
            self.levels[idx] = ("zero",)
        elif "mvar" in rec:
            self.levels[idx] = ("mvar",)
        else:
            self._error(f"line {lineno}: unknown level record")

    def _expr(self, lineno: int, rec: dict) -> None:
        idx = rec["ie"]
        here = len(self._kname)
        if idx != here:
            self._error(f"line {lineno}: expression index {idx} out of order (expected {here}); the stream must be dense")
            self._broken = True
            return
        kind = next((k for k in rec if k != "ie"), None)
        parsed = expr_record(kind, rec.get(kind))
        if parsed is None:
            self._error(f"line {lineno}: unknown expression kind {kind}")
            children, consts = [], []
        else:
            _, consts, children = parsed
        for child in children:
            if not (isinstance(child, int) and 0 <= child < here):
                self._error(f"line {lineno}: expression {idx} names child {child}, which is not earlier in the stream")
                self._broken = True
                return
        n = len(children)
        self._k0.append(children[0] if n > 0 else NONE)
        self._k1.append(children[1] if n > 1 else NONE)
        self._k2.append(children[2] if n > 2 else NONE)
        self._kname.append(consts[0] if consts else NONE)    # a node names at most one constant (const, proj)

    def _decl(self, lineno: int, rec: dict) -> None:
        kind = next((k for k in rec if k in DECL_KINDS), None)
        if kind is None:
            self._error(f"line {lineno}: unknown record {sorted(rec)[:3]}")
            return
        name_of = lambda i: self.names[i] if 0 <= i < len(self.names) else f"?{i}"
        decls, ctors = decl_records(kind, rec[kind], name_of)
        for nid, decl in decls:
            for e in (decl.type_idx, decl.value_idx, *decl.extra_exprs):
                if e is not None and not (isinstance(e, int) and 0 <= e < len(self._kname)):
                    self._error(f"line {lineno}: {decl.name} names expression {e}, which is not earlier in the stream")
            if decl.name in self.decls:
                self._error(f"line {lineno}: declaration {decl.name} defined twice")
                continue
            self.decls[decl.name] = decl
            self._decl_id[decl.name] = nid
            self._order.append((nid, decl))
        self.ctors.update(ctors)

    # ---- the analysis ---------------------------------------------------------------------------
    def _consts(self, roots) -> set[int]:
        """Every constant named anywhere in the expressions ``roots`` (each node visited once per call)."""
        if self._stamp is None:
            self._stamp = array("I", [NONE]) * len(self._kname)
        stamp = self._next_stamp
        self._next_stamp += 1
        mark, k0, k1, k2, kname = self._stamp, self._k0, self._k1, self._k2, self._kname
        out: set[int] = set()
        stack = [r for r in roots if r is not None and 0 <= r < len(kname)]
        visits = 0
        while stack:
            i = stack.pop()
            if mark[i] == stamp:
                continue
            mark[i] = stamp
            visits += 1
            c = kname[i]
            if c != NONE:
                out.add(c)
            a = k0[i]
            if a != NONE:
                if mark[a] != stamp:
                    stack.append(a)
                b = k1[i]
                if b != NONE:
                    if mark[b] != stamp:
                        stack.append(b)
                    d = k2[i]
                    if d != NONE and mark[d] != stamp:
                        stack.append(d)
        self.node_visits += visits
        return out

    def _intern(self, elems: frozenset) -> int:
        sid = self._set_ids.get(elems)
        if sid is None:
            sid = len(self._sets)
            self._sets.append(elems)
            self._set_ids[elems] = sid
        return sid

    def _union(self, a: int, b: int) -> int:
        if a == b or b == 0:
            return a
        if a == 0:
            return b
        key = (a, b) if a < b else (b, a)
        sid = self._union_memo.get(key)
        if sid is None:
            sid = self._intern(self._sets[a] | self._sets[b])
            self._union_memo[key] = sid
        return sid

    def _own(self, nid: int, decl: Decl) -> int:
        own = []
        if decl.kind == "axiom":
            own.append(nid << 3 | AXIOM)
        # one execution mark per declaration, with Export.execution_ledger's precedence
        if decl.unsafe or decl.safety == "unsafe":
            own.append(nid << 3 | UNSAFE)
        elif decl.safety == "partial":
            own.append(nid << 3 | PARTIAL)
        elif decl.kind == "opaque":
            own.append(nid << 3 | OPAQUE)
        if nid in self._marked_ids:
            own.append(nid << 3 | LEAN_MARK)
        return self._intern(frozenset(own)) if own else 0

    def _analyse(self) -> None:
        if self._broken:
            return
        declared = {nid for nid, _ in self._order}
        summary = self._summary
        later: dict[int, list[int]] = {}
        missing: set[int] = set()
        for nid, decl in self._order:
            acc = self._own(nid, decl)
            pending = []
            for c in self._consts((decl.type_idx, decl.value_idx, *decl.extra_exprs)):
                sid = summary.get(c)
                if sid is not None:
                    acc = self._union(acc, sid)
                elif c in declared:
                    pending.append(c)                          # later in the stream, or this declaration itself
                else:
                    missing.add(c)
            summary[nid] = acc
            if pending:
                later[nid] = pending
        self.later_references = sum(len(v) for v in later.values())
        changed = True
        while changed:                                         # fixpoint over the few later references
            changed = False
            for nid, refs in later.items():
                acc = summary[nid]
                for c in refs:
                    acc = self._union(acc, summary[c])
                if acc != summary[nid]:
                    summary[nid] = acc
                    changed = True
        self.unresolved_references = len(missing)

    def _reached(self, name: str) -> frozenset:
        nid = self._decl_id.get(name)
        return self._sets[self._summary.get(nid, 0)] if nid is not None else frozenset()

    # ---- the ledgers, as Export computes them ----------------------------------------------------
    def logical_ledger(self, target: str) -> list[str]:
        """Every axiom declaration reachable from ``target`` (inclusive), through types and values."""
        return sorted(self.names[e >> 3] for e in self._reached(target) if e & 7 == AXIOM)

    def type_ledger(self, target: str) -> list[str]:
        """Every axiom reachable from the *type* of ``target`` (then through types and values)."""
        decl = self.decls.get(target)
        if decl is None or decl.type_idx is None or self._broken:
            return []
        acc = 0
        for c in self._consts((decl.type_idx,)):
            acc = self._union(acc, self._summary.get(c, 0))
        return sorted(self.names[e >> 3] for e in self._sets[acc] if e & 7 == AXIOM)

    def execution_ledger(self, target: str) -> list[str]:
        out = []
        for e in self._reached(target):
            tag, name = e & 7, self.names[e >> 3]
            if tag == UNSAFE:
                out.append(f"unsafe:{name}")
            elif tag == PARTIAL:
                out.append(f"partial:{name}")
            elif tag == OPAQUE and f"{name}._unsafe_rec" in self.decls:
                # a `partial def`: the opaque constant a proof reaches is linked to its code by name only (r20)
                out.append(f"partial:{name}")
        return sorted(out)

    def lean_marked(self, target: str) -> list[str]:
        """The ``marked`` declarations (Lean-side boundaries: implemented_by, extern) reachable from ``target``."""
        return sorted(self.names[e >> 3] for e in self._reached(target) if e & 7 == LEAN_MARK)

    # ---- pass 2 ---------------------------------------------------------------------------------
    def project(self, names) -> Export:
        """An `Export` holding only the declarations ``names`` (an inductive also with its constructors) and the
        expressions they reach: what the statement comparison reads."""
        want = {n for n in names if n in self.decls}
        for n in list(want):
            if self.decls[n].kind == "inductive":
                want.update(c for c in self.ctors.get(n, []) if c in self.decls)
        need: set[int] = set()
        k0, k1, k2 = self._k0, self._k1, self._k2
        stack = [e for n in want for e in (self.decls[n].type_idx, self.decls[n].value_idx, *self.decls[n].extra_exprs)
                 if isinstance(e, int) and 0 <= e < len(self._kname)]
        while stack:
            i = stack.pop()
            if i in need:
                continue
            need.add(i)
            for k in (k0[i], k1[i], k2[i]):
                if k != NONE and k not in need:
                    stack.append(k)
        exp = Export(format_version=self.format_version, lean_version=self.lean_version, lean_githash=self.lean_githash,
                     exporter=self.exporter, errors=list(self.errors), records=self.records)
        exp.names = _Names(self.names)
        exp.levels = self.levels
        remaining = len(need)
        if remaining:
            with open(self.path, "rb") as stream:
                for raw in stream:
                    m = _IE.search(raw)
                    if m is None or int(m.group(1)) not in need:
                        continue
                    rec = json.loads(raw)
                    idx = rec.get("ie")
                    if idx not in need or idx in exp.nodes:
                        continue
                    kind = next((k for k in rec if k != "ie"), None)
                    parsed = expr_record(kind, rec.get(kind))
                    if parsed is None:
                        continue
                    exp.nodes[idx], exp.expr_consts[idx], exp.expr_children[idx] = parsed
                    remaining -= 1
                    if remaining == 0:
                        break
        if remaining:
            exp.errors.append(f"pass 2 found {len(need) - remaining} of {len(need)} expressions: the file changed")
        exp.decls = {n: self.decls[n] for n in want}
        exp.ctors = {n: self.ctors[n] for n in want if n in self.ctors}
        return exp
