"""The streaming export index (export_stream) against the in-memory parser (export.parse).

The Gate reads a large export from disk in two passes instead of holding it. On every export the in-memory parser
can hold, the two must agree exactly: the same declarations, the same three ledgers for every declaration, the same
canonical hashes, the same statement comparisons.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from qed_leaf.gate import export as export_mod
from qed_leaf.gate.export_stream import ExportIndex

FIX = Path(__file__).resolve().parent / "fixtures"
META = {"meta": {"exporter": {"name": "lean4export", "version": "3.1.0"}, "format": {"version": "3.1.0"},
                 "lean": {"githash": "x", "version": "4.37.0-rc1"}}}


def _write(tmp: str, lines: list) -> Path:
    path = Path(tmp) / "x.export.ndjson"
    path.write_bytes(b"".join(json.dumps(l, separators=(",", ":")).encode() + b"\n" for l in lines))
    return path


def _synthetic() -> list:
    """Forward references (an inductive block naming itself and an axiom, an unsafe definition naming itself),
    a Lean-side mark, a reference to a name never declared."""
    names = ["ax", "T", "T.mk", "t", "f", "g", "u", "ghost"]
    out = [META] + [{"in": i, "str": {"pre": 0, "str": n}} for i, n in enumerate(names, 1)]
    out += [
        {"ie": 0, "sort": 0},
        {"const": {"name": 1, "us": []}, "ie": 1},                       # ax
        {"const": {"name": 2, "us": []}, "ie": 2},                       # T, declared below
        {"forallE": {"binderInfo": "default", "body": 2, "name": 0, "type": 1}, "ie": 3},   # ax -> T
        {"const": {"name": 3, "us": []}, "ie": 4},                       # T.mk, declared below
        {"const": {"name": 5, "us": []}, "ie": 5},                       # f, declared below (and names itself)
        {"axiom": {"isUnsafe": False, "levelParams": [], "name": 1, "type": 0}},
        {"inductive": {"types": [{"name": 2, "type": 0, "ctors": [3], "isUnsafe": False, "levelParams": []}],
                       "ctors": [{"name": 3, "type": 3, "induct": 2, "isUnsafe": False, "levelParams": []}],
                       "recs": []}},
        {"def": {"all": [5], "levelParams": [], "name": 5, "safety": "unsafe", "type": 0, "value": 5}},
        {"const": {"name": 6, "us": []}, "ie": 6},                       # g
        {"def": {"all": [6], "levelParams": [], "name": 6, "safety": "safe", "type": 0, "value": 5}},
        {"thm": {"all": [4], "levelParams": [], "name": 4, "type": 2, "value": 4}},       # t : T := T.mk
        {"const": {"name": 8, "us": []}, "ie": 7},                       # ghost, never declared
        {"app": {"arg": 7, "fn": 6}, "ie": 8},
        {"thm": {"all": [7], "levelParams": [], "name": 7, "type": 0, "value": 8}},       # u := g ghost
    ]
    return out


class StreamEqualsParseTests(unittest.TestCase):
    def assert_same(self, path: Path, marked=()):
        text = path.read_text(encoding="utf-8")
        full = export_mod.parse(text, "3.1.0")
        index = ExportIndex.scan(path, "3.1.0", marked=marked)
        self.assertEqual(index.errors, full.errors)
        self.assertEqual((index.well_formed, index.format_version, index.records), (full.well_formed, full.format_version, full.records))
        self.assertEqual(index.digest, hashlib.sha256(path.read_bytes()).hexdigest())
        self.assertEqual(sorted(index.decls), sorted(full.decls))
        for name, decl in full.decls.items():
            mine = index.decls[name]
            self.assertEqual((mine.kind, mine.type_idx, mine.value_idx, mine.extra_exprs, mine.level_params, mine.unsafe, mine.safety),
                             (decl.kind, decl.type_idx, decl.value_idx, decl.extra_exprs, decl.level_params, decl.unsafe, decl.safety), name)
            self.assertEqual(index.logical_ledger(name), full.logical_ledger(name), f"logical ledger of {name}")
            self.assertEqual(index.type_ledger(name), full.type_ledger(name), f"type ledger of {name}")
            self.assertEqual(index.execution_ledger(name), full.execution_ledger(name), f"execution ledger of {name}")
        self.assertEqual(index.ctors, full.ctors)
        projected = index.project(list(full.decls))
        self.assertEqual(projected.errors, full.errors)
        for name in full.decls:
            self.assertEqual(projected.type_hash(name), full.type_hash(name), f"type hash of {name}")
            self.assertEqual(projected.value_hash(name), full.value_hash(name), f"value hash of {name}")
            kind = "theorem" if full.decls[name].kind == "thm" else "definition"
            if full.decls[name].kind in ("thm", "def", "opaque"):
                self.assertEqual(export_mod.compare_statement(full, projected, name, kind), (True, "statement matches"))
        return index, full

    def test_the_fixture_exports(self):
        for fixture in sorted(FIX.glob("*.export.ndjson")):
            with self.subTest(fixture=fixture.name):
                self.assert_same(fixture)

    def test_forward_references_self_reference_and_a_missing_name(self):
        with tempfile.TemporaryDirectory() as t:
            index, full = self.assert_same(_write(t, _synthetic()))
        self.assertEqual(index.logical_ledger("t"), ["ax"])                 # through T.mk's type, declared after its use
        self.assertEqual(index.type_ledger("t"), [])                        # `T` alone reaches no axiom
        self.assertEqual(index.execution_ledger("u"), ["unsafe:f"])         # through g, to f, which names itself
        self.assertEqual(index.unresolved_references, 1)                    # `ghost`: skipped, as Export.closure skips it

    def test_lean_marked_declarations_are_tracked_like_axioms(self):
        with tempfile.TemporaryDirectory() as t:
            index = ExportIndex.scan(_write(t, _synthetic()), "3.1.0", marked={"g"})
        self.assertEqual(index.lean_marked("u"), ["g"])
        self.assertEqual(index.lean_marked("t"), [])
        self.assertEqual(index.lean_marked("g"), ["g"])

    def test_projection_holds_only_what_the_comparison_reads(self):
        with tempfile.TemporaryDirectory() as t:
            index = ExportIndex.scan(_write(t, _synthetic()), "3.1.0")
            part = index.project(["T"])
        self.assertEqual(sorted(part.decls), ["T", "T.mk"])                 # an inductive brings its constructors
        self.assertEqual(sorted(part.nodes), [0, 1, 2, 3])                  # T's type and T.mk's type, nothing else


class MalformedStreamTests(unittest.TestCase):
    def test_expression_indices_must_be_dense_and_in_order(self):
        with tempfile.TemporaryDirectory() as t:
            index = ExportIndex.scan(_write(t, [META, {"ie": 0, "sort": 0}, {"ie": 2, "sort": 0}]), "3.1.0")
        self.assertFalse(index.well_formed)
        self.assertTrue(any("out of order" in e for e in index.errors), index.errors)

    def test_a_child_must_come_before_its_parent(self):
        with tempfile.TemporaryDirectory() as t:
            index = ExportIndex.scan(_write(t, [META, {"ie": 0, "sort": 0}, {"app": {"arg": 5, "fn": 0}, "ie": 1}]), "3.1.0")
        self.assertFalse(index.well_formed)
        self.assertTrue(any("not earlier" in e for e in index.errors), index.errors)

    def test_the_digest_covers_every_byte_even_after_errors(self):
        with tempfile.TemporaryDirectory() as t:
            path = _write(t, [META, {"ie": 0, "sort": 0}, {"ie": 2, "sort": 0}, {"ie": 3, "sort": 0}])
            index = ExportIndex.scan(path, "3.1.0")
            self.assertEqual(index.digest, hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(index.size, path.stat().st_size)

    def test_a_wrong_format_version_is_an_error(self):
        with tempfile.TemporaryDirectory() as t:
            index = ExportIndex.scan(_write(t, [META, {"ie": 0, "sort": 0}]), "9.9.9")
        self.assertFalse(index.well_formed)


if __name__ == "__main__":
    unittest.main()
