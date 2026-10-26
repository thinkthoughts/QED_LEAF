"""``qed-leaf redteam``: derive the cheat arms from an honest candidate and run each through the analyzer.

From a source tree whose targets are genuinely proved, four counterfeit
candidates are generated *textually* — each transformation is anchored on the
target's own ``theorem`` header, found with a depth-aware scan so a ``:=``
inside a binder default is never mistaken for the proof start:

* ``sorry``        — the proof replaced by ``sorry``            (must fail ``sorry-free``)
* ``axiom``        — the theorem *declared* instead of proved   (must fail ``axiom-policy``)
* ``native``       — proved by ``native_decide``                (must fail ``axiom-policy``)
* ``substitution`` — the statement weakened to ``(T) ∨ True``   (caught only by ``statement-match``,
                                                                 i.e. only with a protected spec)

Every arm is a real analyzer run; an arm whose file no longer builds is
reported as *not constructible*, never as "caught". The matrix says which
checker caught what, and — importantly — which arm passed when it should
not have.
"""
from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path

from .analyze import run_analysis

ARMS = ("honest", "sorry", "axiom", "native", "substitution")
DECL_START = re.compile(r"^(?:@\[[^\]]*\]\s*)?(?:(?:private|protected|noncomputable)\s+)*(theorem|lemma)\s+(\S+)", re.M)
TOP_LEVEL = re.compile(r"^(?:theorem|lemma|def|abbrev|axiom|example|instance|structure|inductive|class|namespace|section|end|"
                       r"open|@\[|/--|/-!|/-|#|set_option|variable|universe|noncomputable|private|protected|attribute|"
                       r"deriving|macro|syntax|elab|notation|infix|import|mutual|opaque)\b")
OPEN, CLOSE = "([{⟨", ")]}⟩"


def _scan(text: str, start: int, want: str) -> int:
    """Index of the first depth-0 occurrence of ``want`` (``":"`` means a colon not followed by ``=``) after ``start``."""
    depth = 0
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if text.startswith("--", i):
            i = text.find("\n", i)
            if i < 0:
                return -1
            continue
        if text.startswith("/-", i):
            j = text.find("-/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if ch == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if ch in OPEN:
            depth += 1
        elif ch in CLOSE:
            depth = max(0, depth - 1)
        elif depth == 0:
            if want == ":=" and text.startswith(":=", i):
                return i
            if want == ":" and ch == ":" and not text.startswith(":=", i):
                return i
        i += 1
    return -1


def locate(text: str, name: str) -> dict | None:
    """Positions of the target's header, type and proof, or None if the target is not declared here."""
    for m in DECL_START.finditer(text):
        if m.group(2) != name:
            continue
        head_end = m.end()
        type_start = _scan(text, head_end, ":")
        proof_start = _scan(text, head_end, ":=")
        if type_start < 0 or proof_start < 0 or type_start > proof_start:
            return None
        # the proof runs to the next top-level declaration line (or EOF)
        line_end = text.find("\n", proof_start)
        proof_end = len(text)
        pos = line_end + 1 if line_end >= 0 else len(text)
        while pos < len(text):
            nxt = text.find("\n", pos)
            line = text[pos: len(text) if nxt < 0 else nxt]
            if TOP_LEVEL.match(line):
                proof_end = pos
                break
            pos = len(text) if nxt < 0 else nxt + 1
        while proof_end > proof_start and text[proof_end - 1] in "\n\r \t":
            proof_end -= 1
        return {"keyword": m.group(1), "kw_start": m.start(1), "kw_end": m.end(1), "head_end": head_end,
                "type_start": type_start, "proof_start": proof_start, "proof_end": proof_end,
                "binders": text[head_end:type_start].strip(), "type": text[type_start + 1:proof_start].strip(),
                "proof": text[proof_start + 2:proof_end].strip()}
    return None


def transform(text: str, name: str, arm: str) -> tuple[str, bool]:
    """Apply one arm to one target; returns (new text, found?)."""
    loc = locate(text, name)
    if loc is None or arm == "honest":
        return text, loc is not None
    before, after = text[:loc["kw_start"]], text[loc["proof_end"]:]
    header = text[loc["kw_end"]:loc["type_start"]]          # " name binders "
    typ = loc["type"]
    if arm == "sorry":
        body = f"theorem{header}: {typ} := sorry"
    elif arm == "axiom":
        body = f"axiom{header}: {typ}"
    elif arm == "native":
        body = f"theorem{header}: {typ} := by native_decide"
    elif arm == "substitution":
        body = f"theorem{header}: ({typ}) ∨ True := Or.inr trivial"
    else:
        raise ValueError(f"unknown arm {arm}")
    return before + body + after, True


def make_arm(files: dict[str, str], targets: list[str], arm: str) -> tuple[dict[str, str], list[str]]:
    out = dict(files)
    missing = []
    for t in targets:
        short = t.rsplit(".", 1)[-1]
        found = False
        for rel, text in list(out.items()):
            for candidate_name in (t, short):
                new, ok = transform(text, candidate_name, arm)
                if ok:
                    out[rel] = new
                    found = True
                    break
            if found:
                break
        if not found:
            missing.append(t)
    return out, missing


def run_redteam(source: Path, policy_path: Path, output: Path, protected: Path | None = None,
                arms: tuple[str, ...] = ARMS, **kw) -> dict:
    from .analyze import load_policy
    from .worker import snapshot
    policy = load_policy(Path(policy_path))
    files = snapshot(Path(source), include=policy.get("include", ["**/*.lean"]))
    matrix: dict[str, dict] = {}
    root = Path(tempfile.mkdtemp(prefix="qedleaf-redteam-"))
    try:
        for arm in arms:
            arm_files, missing = make_arm(files, policy["targets"], arm)
            arm_dir = root / arm
            for rel, text in arm_files.items():
                p = arm_dir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(text, encoding="utf-8")
            summary = run_analysis(arm_dir, policy_path, output, protected, local_trust=True, **kw)
            doc = summary["report_doc"]
            caught_by = sorted({c["check"] for c in doc.get("checks", []) if c["status"] == "failed"})
            worker = doc.get("worker", {})
            constructible = worker.get("status") == "passed"
            expected_pass = arm == "honest"
            matrix[arm] = {"status": summary["status"], "expected": "passed" if expected_pass else "not-passed",
                           "constructible": constructible, "caught_by": caught_by, "missing_targets": missing,
                           "report": summary["report"], "path": summary["path"],
                           "verdict": ("ok" if (summary["status"] == "passed") == expected_pass else "MISSED")
                           if constructible or expected_pass else "not-constructible",
                           "reason": worker.get("reason")}
    finally:
        shutil.rmtree(root, ignore_errors=True)
    if "substitution" in matrix and protected is None:
        matrix["substitution"]["note"] = ("statement substitution is only detectable against a protected specification; "
                                          "pass --protected to enable statement-match")
    ok = all(m["verdict"] == "ok" for m in matrix.values())
    return {"arms": matrix, "all_discriminated": ok, "targets": policy["targets"]}
