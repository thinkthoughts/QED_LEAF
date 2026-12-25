# RLT-QED-001A: trust boundary

What is proved, what is checked by running, and what is trusted, for QED_LEAF at `a37b039`.

| # | Layer | Standing | Established by | Still trusted |
|---|---|---|---|---|
| 1 | Mathematical statement | **human judgment** | a person comparing Lean text with the intended claim | the reader; the choice of definitions |
| 2 | Kernel-checked proof | **checked by execution** | Lean's build and `leanchecker --fresh`; con-leche where the profile requires it | the kernel, the `.olean` and export formats, the compiler and hardware |
| 3 | Evidence production | **operational** | Python and Lean adapters, tested by example | about 4,700 lines of Python under `qed_leaf/gate`, the adapters, Landlock, the filesystem between steps |
| 4 | Decision policy | **formally proved** as a function; compiled for use | 20 theorems over `Profile` and `Evidence` | the JSON parser, Lean's compiler, the choice of profile |
| 5 | Independent replay | **checked by execution** | external kernels on the Gate's own export | the export is shared by con-leche, con-ron, nanoda and lean4lean |
| 6 | Human acceptance | **recorded, unauthenticated** | `qed-leaf review` writes a record bound to a report digest | the reviewer's identity is free text |

## What the 20 theorems say

They relate `decide` to the evidence document it receives. If it returns `passed`, that document says every required checker accepted every target, both ledgers are within the permitted lists, the environment flags hold, targets are present, obligations are satisfied, the profile matches and the disagreement flag is clear.

Three readings matter for use:

- **`e.cell c t` is the first matching row.** "Every required checker accepted" means the first row for each pair says `accepted`. Uniqueness of rows comes from the Python writer (control D1).
- **Lists beside the flags carry no weight.** The policy reads the disagreement flag. Entries in `disagreements` and `environment_problems` bind only when the producer also changes a field the policy reads (K2, K3).
- **The quantifiers range over the profile.** With no targets or no required checkers, they hold vacuously (Z1, Z2). The profile loader refuses the first and accepts the second.

The theorems are silent on whether the evidence is true. That is layer 3.

## From source to executable

| Step | Evidence in 001A |
|---|---|
| Lean source of `decide` ↔ interpreter | 45 of 45 controls agree |
| Lean source ↔ compiled executable | 45 of 45 controls agree; rebuilding gives the same SHA-256 |
| executable ↔ independent model | 3,000 of 3,000 random documents agree |
| Python pre-check ↔ policy | Python `passed` always implied policy `passed`; 13 of 3,000 differ between `failed` and `inconclusive` |

These are tests. A refinement proof for the parser, the compiler or the Python code is absent, as upstream also states.

## Running without an AI model

**Yes, for the whole replay.** Building, checking, deciding, comparing and sealing use Lean, the pinned checkers, Python's standard library and shell scripts. The isolated runs had no network. Upstream's advisor is optional, and its output has no field in the policy (V1, V3, H5).

Two human steps remain outside any tool: reading layer 1, and deciding layer 6. An AI model wrote this registration and these reports, and upstream discloses AI assistance in writing QED_LEAF. Neither enters a verdict; both are reasons for an independent reader.
