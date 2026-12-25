#!/usr/bin/env python3
"""RLT-QED-001A A4: the same inputs through QED_LEAF and RLT-RV.

    shared_fixtures.py --repo R --rv TREE --label L --runs CATALOG_DIR --policy-results F --out F
X-series: Gate exports read by RLT-RV's own reader; its axiom closure and statement digests beside the Gate's cells.
N-series: the policy controls expressed as RLT-RV run statuses (accepted PASS, rejected FAIL, stale identity STALE,
anything else BLOCKED; a missing row is BLOCKED). The bridge is ours; inputs RLT-RV has no field for are `unsupported`.
L1: whether each reader records a dependency for a literal. An observation, whatever it shows.
"""
import argparse, copy, gzip, importlib, json, sys, tempfile
from pathlib import Path
ap = argparse.ArgumentParser()
for x in ("--repo", "--rv", "--label", "--runs", "--policy-results", "--out"):
    ap.add_argument(x, required=True)
a = ap.parse_args()
sys.path[:0] = [a.rv + "/src", a.repo, str(Path(__file__).parent)]
from rlt_rv.backends import lean_export as rx                                   # noqa: E402
from rlt_rv import semantics as sem                                            # noqa: E402
from qed_leaf.gate import export as qx                                         # noqa: E402
import policy_controls as pc                                                   # noqa: E402
try:
    ident = importlib.import_module("rlt_rv.backends.axiom_identity")
except ImportError:
    ident = None
res = {"schema": "rlt-qed-001a/shared-results/1", "rlt_rv": a.label, "exports": [], "decisions": []}
tmp = Path(tempfile.mkdtemp()); gate = json.loads(Path(a.runs, "results.json").read_text())["rows"]
for d in sorted(Path(a.runs, "runs").iterdir()):
    fs = {n: d / f"{n}.export.ndjson.gz" for n in ("Challenge", "Solution")}
    if not all(f.exists() for f in fs.values()):
        continue
    row = {"fixture": d.name, "gate": gate[d.name]["status"], "targets": {}}
    try:
        E = {}
        for n, f in fs.items():
            p = tmp / f"{d.name}-{n}.ndjson"; p.write_bytes(gzip.decompress(f.read_bytes())); E[n] = rx.read(p)
        for t in (pc.T, pc.W):
            names, missing = E["Solution"].closure({t})
            ax = sorted(E["Solution"].axioms_in(names))
            same = E["Challenge"].declarations[t].statement_sha256 == E["Solution"].declarations[t].statement_sha256
            led = gate[d.name]["ledgers"].get(t, {}).get("logical")
            sm = gate[d.name]["matrix"].get(f"statement-match|{t}")
            row["targets"][t] = {"rv_axioms": ax, "gate_logical_ledger": led, "axioms_agree": ax == led, "rv_statement_same": same,
                                 "gate_statement_match": sm, "statement_agree": same == (sm == "accepted"), "missing": sorted(missing)[:5]}
        if ident:
            p = tmp / f"{d.name}-Solution.ndjson"; f = ident.identities(p); row["axiom_identity"] = {k: v["basis"] for k, v in ident.judge(sorted(f), f, {}, {}).items()}
    except (rx.ExportError, KeyError) as x:
        row["error"] = f"{type(x).__name__}: {x}"
    res["exports"].append(row)
doc = json.loads(Path(a.repo, "protected/profiles/lean-4.33.1-conleche-pilot.v2.json").read_text())
pol = {r["id"]: r for r in json.loads(Path(a.policy_results).read_text())["controls"]}
UN = {"H2", "R3", "R4", "M8", "M9", "M11", "M12", "R5", "R6", "R7", "D3", "D4", "D5", "K1", "K2", "K3", "S3", "S4", "S5"}
for i, g, t, f, req, _, _ in pc.ops():
    p, e = copy.deepcopy(doc), pc.base(doc); f(p, e)
    r = {"id": i, "required": req, "qed_leaf": pol[i]["policy"]}
    if i in UN:
        r["rlt_rv"] = "unsupported"
    else:
        stale = e["profile"] != {"id": p["id"], "digest": p["digest"]}
        reqs = []
        for x in p["targets"]:
            for c in [c["name"] for c in p["checkers"] if c["required"]]:
                runs = ["STALE" if stale else {"accepted": "PASS", "rejected": "FAIL"}.get(m["state"], "BLOCKED") for m in e["matrix"] if (m["checker"], m["target"]) == (c, x["name"])] or ["BLOCKED"]
                eff, _ = sem.effective_independent("semantic", "NOT_CHECKED", sem.aggregate(runs))
                v, _ = sem.decide(eff, sem.profile([]))
                reqs.append(sem.ReqFacts(f"{x['name']}/{c}", True, v, True, stale=stale))
        st = sem.overall(reqs, 0, 0)["status"]
        r["rlt_rv"] = st; r["rv_requirement_met"] = {"VERIFIED": "passed", "FAIL": "failed"}.get(st, "inconclusive") in req.split("|")
    res["decisions"].append(r)
# L1: one honest declaration whose value is a numeral, given to both readers
q = qx.expr_record("natVal", "5")
res["L1"] = {"status": "UNVERIFIED", "qed_leaf_constants_of_a_numeral": q[1], "rlt_rv_reader_kinds": sorted(rx._EXPR_KINDS),
             "note": "developer observation of one parser function; standing changes only after independent establishment"}
Path(a.out).write_text(json.dumps(res, indent=1, default=str))
for r in res["exports"]: print(r["fixture"], r["gate"], r.get("error") or {k: (v["axioms_agree"], v["statement_agree"]) for k, v in r["targets"].items()}, r.get("axiom_identity"))
print([(r["id"], r["qed_leaf"], r["rlt_rv"]) for r in res["decisions"] if r["rlt_rv"] != "unsupported" and not r["rv_requirement_met"]])
