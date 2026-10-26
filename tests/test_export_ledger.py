"""The export-side execution ledger (red team r20).

Lean 4.33.1 elaborates `partial def f` into an `opaque f` (a safe inhabitant, no attribute) and
`f._unsafe_rec` (the real recursive code, `safety := partial`), linked by name convention only. A proof
that reaches `f` never reaches `f._unsafe_rec`, so the convention has to be read off the export.
"""
from __future__ import annotations

import unittest

from qed_leaf.gate import export as export_mod


def _export(with_unsafe_rec: bool) -> export_mod.Export:
    exp = export_mod.Export(format_version="3.1.0", records=3)
    exp.names = {0: "", 1: "t", 2: "spin", 3: "spin._unsafe_rec"}
    exp.expr_consts = {0: [2]}                      # expression 0 mentions `spin`
    exp.decls = {
        "t": export_mod.Decl("t", "thm", type_idx=0, value_idx=None),
        "spin": export_mod.Decl("spin", "opaque", type_idx=None, value_idx=None),
    }
    if with_unsafe_rec:
        exp.decls["spin._unsafe_rec"] = export_mod.Decl("spin._unsafe_rec", "def", type_idx=None, value_idx=None,
                                                        safety="partial")
    return exp


class ExportExecutionLedgerTests(unittest.TestCase):
    def test_partial_def_is_marked_through_its_opaque_constant(self):
        exp = _export(with_unsafe_rec=True)
        self.assertIn("spin", exp.closure(["t"]))
        self.assertNotIn("spin._unsafe_rec", exp.closure(["t"]))     # never reached by the proof itself
        self.assertEqual(exp.execution_ledger("t"), ["partial:spin"])

    def test_a_plain_opaque_constant_is_not_a_boundary(self):
        exp = _export(with_unsafe_rec=False)
        self.assertEqual(exp.execution_ledger("t"), [])

    def test_the_unsafe_rec_itself_is_partial_when_reached(self):
        exp = _export(with_unsafe_rec=True)
        exp.expr_consts = {0: [2, 3]}
        self.assertEqual(exp.execution_ledger("t"), ["partial:spin", "partial:spin._unsafe_rec"])


if __name__ == "__main__":
    unittest.main()
