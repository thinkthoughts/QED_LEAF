"""QED_LEAF Advisor.

The Advisor produces findings, code-action proposals, vacuity probes and
mutation results. Its output is NEVER Gate evidence: the Gate package does not
import this package (enforced by tests/test_gate_m1.py::SeparationTests). The
Advisor may read the Gate's pure, read-only helpers (export parsing, hashing)
to describe results, but it cannot change a verdict.
"""
