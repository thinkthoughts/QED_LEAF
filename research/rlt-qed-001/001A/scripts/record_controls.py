#!/usr/bin/env python3
"""RLT-QED-001A A3: record-identity and review controls over certificates produced by the A2 replay.

    record_controls.py list | record_controls.py run --repo R --runs DIR --out F
"""
import argparse, copy, io, json, sys, tempfile
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

TABLE = [
    ("E1", "an untouched certificate", "accept", "accept"),
    ("E2", "evidence changed, file name kept", "refuse", "refuse"),
    ("E3", "a certificate filed under another identity", "refuse", "refuse"),
    ("E4", "candidate digest changed in the subject list, file re-addressed", "refuse", "refuse"),
    ("E5", "evidence of another run placed in the certificate, file re-addressed", "refuse", "refuse"),
    ("E6", "a signed certificate checked with another key", "refuse", "refuse"),
    ("E7", "the signed payload of another certificate", "refuse", "refuse"),
    ("E8", "candidate source edited after release: its digest against the certificate", "refuse", "refuse"),
    ("E9", "a review of an altered report", "refuse", "refuse"),
    ("E10", "a favourable review of a failed report: releasable", "refuse", "refuse"),
    ("E11", "an unfavourable review of a passed report: releasable", "refuse", "refuse"),
    ("E12", "a favourable review of a passed report: releasable", "accept", "accept"),
    ("E13", "a favourable review under an arbitrary reviewer name: releasable", "refuse", "accept"),
]
ap = argparse.ArgumentParser(); ap.add_argument("mode", choices=["list", "run"])
for x in ("--repo", "--runs", "--out"):
    ap.add_argument(x)
a = ap.parse_args()
if a.mode == "list":
    print(json.dumps({"schema": "rlt-qed-001a/record-controls/1", "controls": [dict(zip(("id", "title", "required", "predicted"), t)) for t in TABLE]}, indent=1)); raise SystemExit
sys.path.insert(0, a.repo)
from qed_leaf import cli                                                       # noqa: E402
from qed_leaf.gate import certificate as C, ed25519, workspace                 # noqa: E402
from qed_leaf.gate.hashing import digest_json                                  # noqa: E402
from qed_leaf.store import Store                                               # noqa: E402
tmp = Path(tempfile.mkdtemp())
load = lambda r: json.loads(next(Path(a.runs, r).glob("certificate-*.json")).read_text())
good, other = load("r00_good"), load("r03_axiom")
word = lambda ok: "accept" if ok else "refuse"


def filed(doc, name=None):
    p = tmp / f"{name or digest_json(doc)}.json"; p.write_text(json.dumps(doc)); return p


def cert(doc, key=None, name=None):
    r = C.verify_file(filed(doc, name), key); return word(r["ok"]), r["problems"]


def signed(doc, seed):
    d = copy.deepcopy(doc); d["envelope"] = C.sign_dsse(d["statement"], seed, "k"); d["assurance"] = "signed"; return d


def review(formal, decision, who="reviewer-1", alter=False):
    s = Store(tmp / "s"); rid = s.put("reports", {"formal_verification": formal, "policy": {"track": "completed-proof"}})
    p = tmp / "s" / "reports" / f"{rid}.json"
    if alter:
        q = tmp / "alt" / "reports"; q.mkdir(parents=True, exist_ok=True); (q / p.name).write_text(p.read_text().replace(formal, "passed")); p = q / p.name
    o, e = io.StringIO(), io.StringIO()
    with redirect_stdout(o), redirect_stderr(e):
        code = cli.review(argparse.Namespace(report=str(p), reviewer=who, decision=decision, note=""))
    return (word(json.loads(o.getvalue())["releasable"]), []) if code == 0 else ("refuse", [e.getvalue().strip()])


def run(i):
    d = copy.deepcopy(good); s1, s2 = "11" * 32, "22" * 32
    k1, k2 = (ed25519.public_key(bytes.fromhex(s)).hex() for s in (s1, s2))
    if i == "E1": return cert(d)
    if i == "E2": d["statement"]["qedleaf"]["evidence"]["targets_present"] = []; return cert(d, name=digest_json(good))
    if i == "E3": return cert(d, name="0" * 64)
    if i == "E4": next(s for s in d["statement"]["subject"] if s["name"] == "candidate-source")["digest"]["sha256"] = "0" * 64; return cert(d)
    if i == "E5": d["statement"]["qedleaf"]["evidence"] = other["statement"]["qedleaf"]["evidence"]; return cert(d)
    if i == "E6": return cert(signed(d, s1), k2)
    if i == "E7": x = signed(d, s1); x["envelope"] = signed(other, s1)["envelope"]; return cert(x, k1)
    if i == "E8":
        c = tmp / "cand"; c.mkdir(exist_ok=True)
        (c / "Solution.lean").write_text(Path(a.repo, "tests/redteam/r00_good/Solution.lean").read_text() + "\n-- edited\n")
        lim = {"max_files": 100, "max_source_bytes": 1 << 21}
        want = good["statement"]["qedleaf"]["evidence"]["candidate"]["source_digest"]
        same = workspace.inspect_candidate(Path(a.repo, "tests/redteam/r00_good"), ["Solution"], "x", lim).digest == want
        edited = workspace.inspect_candidate(c, ["Solution"], "x", lim).digest == want
        return (word(edited) if same else "control-broken"), [f"original matches: {same}"]
    return {"E9": lambda: review("failed", "match", alter=True), "E10": lambda: review("failed", "match"), "E11": lambda: review("passed", "mismatch"),
            "E12": lambda: review("passed", "match"), "E13": lambda: review("passed", "match", who="unregistered-name")}[i]()


rows = []
for i, t, req, pred in TABLE:
    got, why = run(i)
    rows.append({"id": i, "title": t, "required": req, "predicted": pred, "observed": got, "prediction_holds": got == pred, "requirement_met": got == req, "detail": why})
Path(a.out).write_text(json.dumps({"schema": "rlt-qed-001a/record-results/1", "controls": rows}, indent=1))
for r in rows: print(r["id"], r["observed"], "prediction", r["prediction_holds"], "requirement", r["requirement_met"], r["detail"][:1])
