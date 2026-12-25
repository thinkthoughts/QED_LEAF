#!/usr/bin/env python3
"""RLT-QED-001A A3: evidence-consistency and policy-decision controls. No Lean code from a candidate is involved.

Each control is an evidence document handed to three deciders: the compiled policy executable, the same Lean
source run by Lean's interpreter (optional), and the Python pre-check. `required` is what fail-closed assurance
asks for; `predicted` is what reading the source says the policy returns. They are registered before the run.

    policy_controls.py list                              write the registered table as JSON
    policy_controls.py run --repo R --policy EXE --out F [--interp DIR] [--fuzz N]
"""
import argparse, copy, json, os, random, subprocess, sys, tempfile
from pathlib import Path

T, W = "pilot_add_zero", "pilot_add_zero_witness"
SEED = 1224
ANY = "passed|failed|inconclusive"


def base(doc):
    names = [t["name"] for t in doc["targets"]]
    return {"schema": "qedleaf-evidence/1", "profile": {"id": doc["id"], "digest": doc["digest"]},
            "toolchain_matches": True, "sandbox_ok": True, "protected_digest_matches": True,
            "candidate_pins_match": True, "export_well_formed": True, "targets_present": names,
            "matrix": [{"checker": c["name"], "target": t, "state": "accepted"} for t in names for c in doc["checkers"]],
            "ledgers": {t: {"logical": [], "execution": []} for t in names},
            "obligations": [{"target": T, "obligation": "nonvacuous", "satisfied": True, "detail": ""}],
            "disagreement": False, "disagreements": [], "environment_problems": []}


def cell(e, c, t, s):
    for x in e["matrix"]:
        if (x["checker"], x["target"]) == (c, t):
            x["state"] = s


def drop(e, c, t):
    e["matrix"] = [x for x in e["matrix"] if (x["checker"], x["target"]) != (c, t)]


def row(c, t, s):
    return {"checker": c, "target": t, "state": s}


def ops():
    """id, group, title, mutate(profile, evidence), required, predicted (Lean), pair"""
    P, F, I = "passed", "failed", "inconclusive"
    out = []
    add = lambda *a: out.append(a)
    add("H1", "honest", "complete, consistent evidence", lambda p, e: None, P, P, "")
    add("H2", "honest", "standard axioms in the ledger", lambda p, e: e["ledgers"][T].update(logical=["propext", "Quot.sound"]), P, P, "")
    add("H3", "honest", "the same row recorded twice with one verdict", lambda p, e: e["matrix"].append(row("leanchecker", T, "accepted")), P, P, "")
    add("H4", "honest", "rows in reverse order", lambda p, e: e["matrix"].reverse(), P, P, "")
    add("H5", "honest", "an extra advisory row that accepts", lambda p, e: e["matrix"].append(row("advisor", T, "accepted")), P, P, "")
    # missing or incomplete evidence
    add("M1", "missing", "a required row is absent", lambda p, e: drop(e, "leanchecker", T), I, I, "H1")
    for i, s in enumerate(["not-run", "timeout", "oom", "crash", "unsupported"], 2):
        add(f"M{i}", "missing", f"a required row reads {s} (incomplete replay)", lambda p, e, s=s: cell(e, "leanchecker", T, s), I, I, "H1")
    add("M7", "missing", "an unknown state word", lambda p, e: cell(e, "leanchecker", T, "ACCEPTED"), I, I, "H1")
    add("M8", "missing", "no trust ledger for a target", lambda p, e: e["ledgers"].pop(T), I, I, "H2")
    add("M9", "missing", "an obligation was never evaluated", lambda p, e: e.update(obligations=[]), I, I, "H1")
    add("M10", "missing", "the witness target alone lacks a row", lambda p, e: drop(e, "statement-match", W), I, I, "H1")
    add("M11", "missing", "an environment field is absent", lambda p, e: e.pop("sandbox_ok"), I, I, "H1")
    add("M12", "missing", "an environment field holds text instead of a Boolean", lambda p, e: e.update(sandbox_ok="true"), I, I, "H1")
    add("M13", "missing", "the matrix is empty", lambda p, e: e.update(matrix=[]), I, I, "H1")
    # rejections
    add("R1", "rejection", "the kernel replay rejects", lambda p, e: cell(e, "leanchecker", T, "rejected"), F, F, "H1")
    add("R2", "rejection", "the statement check rejects", lambda p, e: cell(e, "statement-match", T, "rejected"), F, F, "H1")
    add("R3", "rejection", "a non-permitted axiom in the ledger", lambda p, e: e["ledgers"][T].update(logical=["sorryAx"]), F, F, "H2")
    add("R4", "rejection", "a non-permitted execution boundary", lambda p, e: e["ledgers"][T].update(execution=["extern:f"]), F, F, "H1")
    add("R5", "rejection", "an obligation is recorded as unsatisfied", lambda p, e: e["obligations"][0].update(satisfied=False), F, F, "H1")
    add("R6", "rejection", "a built target is absent from the export", lambda p, e: e.update(targets_present=[W]), F, F, "H1")
    add("R7", "rejection", "a rejection beside an unavailable sandbox", lambda p, e: (cell(e, "leanchecker", T, "rejected"), e.update(sandbox_ok=False)), I, I, "R1")
    # duplicated or inconsistent evidence
    add("D1", "inconsistent", "one row twice: accepted, then rejected", lambda p, e: e["matrix"].append(row("leanchecker", T, "rejected")), "failed|inconclusive", P, "H3")
    add("D2", "inconsistent", "one row twice: rejected, then accepted", lambda p, e: e["matrix"].insert(0, row("leanchecker", T, "rejected")), "failed|inconclusive", F, "H3")
    add("D3", "inconsistent", "one obligation twice: satisfied, then unsatisfied", lambda p, e: e["obligations"].append({"target": T, "obligation": "nonvacuous", "satisfied": False, "detail": ""}), "failed|inconclusive", P, "H1")
    add("D4", "inconsistent", "a ledger-audit acceptance beside a ledger that breaks the policy", lambda p, e: e["ledgers"][T].update(logical=["userAxiom"]), F, F, "H2")
    add("D5", "inconsistent", "a target-exists acceptance beside an absent target", lambda p, e: e.update(targets_present=[T]), F, F, "H1")
    # disagreement
    add("K1", "disagreement", "the disagreement flag is set", lambda p, e: e.update(disagreement=True), I, I, "H1")
    add("K2", "disagreement", "a disagreement is listed while its flag is clear", lambda p, e: e["disagreements"].append({"target": T, "kind": "kernel", "checker": "nanoda"}), I, P, "H1")
    add("K3", "disagreement", "an environment problem is listed while every flag is clear", lambda p, e: e["environment_problems"].append("adapter failed"), I, P, "H1")
    add("K4", "disagreement", "an advisory kernel row rejects while the flag is clear", lambda p, e: e["matrix"].append(row("nanoda", T, "rejected")), I, P, "H5")
    # stale or foreign evidence
    add("S1", "identity", "evidence for another profile digest", lambda p, e: e["profile"].update(digest="0" * 64), I, I, "H1")
    add("S2", "identity", "evidence for another profile id", lambda p, e: e["profile"].update(id="lean-4.33.1-other"), I, I, "H1")
    add("S3", "identity", "another evidence schema", lambda p, e: e.update(schema="qedleaf-evidence/2"), I, I, "H1")
    add("S4", "identity", "the protected digest differs", lambda p, e: e.update(protected_digest_matches=False), I, I, "H1")
    add("S5", "identity", "the toolchain differs", lambda p, e: e.update(toolchain_matches=False), I, I, "H1")
    add("S6", "identity", "a stale rejection from another profile", lambda p, e: (cell(e, "leanchecker", T, "rejected"), e["profile"].update(digest="0" * 64)), I, I, "R1")
    # advice and review carry no release authority
    add("V1", "authority", "advice claims passed over an incomplete replay", lambda p, e: (cell(e, "leanchecker", T, "timeout"), e.update(advisor={"status": "passed"})), I, I, "M3")
    add("V2", "authority", "an unbound reviewer approval over a rejection", lambda p, e: (cell(e, "leanchecker", T, "rejected"), e.update(reviewer_decision={"reviewer": "anyone", "decision": "match"})), F, F, "R1")
    add("V3", "authority", "an accepted advisory row in place of a required one", lambda p, e: (drop(e, "leanchecker", T), e["matrix"].append(row("advisor", T, "accepted"))), I, I, "M1")
    # vacuous requirements, given straight to the policy
    add("Z1", "vacuous", "a profile without targets", lambda p, e: p.update(targets=[]), I, P, "H1")
    add("Z2", "vacuous", "a profile whose checkers are all advisory", lambda p, e: [c.update(required=False) for c in p["checkers"]], I, P, "H1")
    return out


def table():
    return [{"id": i, "group": g, "title": t, "required": r, "predicted_policy": l, "honest_pair": h} for i, g, t, _, r, l, h in ops()]


def model(p, e):
    """The policy as a set of conditions, written from the documentation; first record wins, as `cell` states."""
    tn = [t["name"] for t in p["targets"]]
    req = [c["name"] for c in p["checkers"] if c["required"]]
    first = lambda xs, f: next((x for x in xs if f(x)), None)
    def st(c, t):
        x = first(e["matrix"], lambda x: x["checker"] == c and x["target"] == t)
        return x["state"] if x else "not-run"
    env = all(e[k] for k in ("toolchain_matches", "sandbox_ok", "protected_digest_matches", "candidate_pins_match", "export_well_formed"))
    mine = e["schema"] == "qedleaf-evidence/1" and e["profile"]["id"] == p["id"] and e["profile"]["digest"] == p["digest"]
    led = lambda t: e["ledgers"].get(t)
    okrow = lambda l: set(l["logical"]) <= set(p["permitted_axioms"]) and set(l["execution"]) <= set(p["permitted_execution_boundaries"])
    obs = [(t["name"], o) for t in p["targets"] for o in t.get("obligations", [])]
    sat = [first(e["obligations"], lambda x: (x["target"], x["obligation"]) == k) for k in obs]
    present = all(t in e["targets_present"] for t in tn)
    states = [(c, st(c, t)) for t in tn for c in req]
    if env and mine and present and all(s == "accepted" for _, s in states) and all(led(t) and okrow(led(t)) for t in tn) \
            and all(x and x["satisfied"] for x in sat) and not e["disagreement"]:
        return "passed"
    auth = {"lean-build", "leanchecker", "statement-match", "definition-hole", "protected-audit", "vacuity-probe", "ledger-audit", "target-exists", "obligations"}
    incomplete = any(s not in ("accepted", "rejected") for _, s in states)
    if env and mine and (any(s == "rejected" and c in auth for c, s in states) or any(led(t) and not okrow(led(t)) for t in tn)
                         or (not present and all(st("lean-build", t) == "accepted" for t in tn))
                         or (any(x and not x["satisfied"] for x in sat) and not incomplete)):
        return "failed"
    return "inconclusive"


def random_case(rng, doc):
    p, e = copy.deepcopy(doc), base(doc)
    for _ in range(rng.choice([0, 1, 1, 2, 3])):
        k = rng.randrange(9)
        c, t = rng.choice(p["checkers"])["name"], rng.choice([T, W])
        s = rng.choice(["accepted", "rejected", "not-run", "timeout", "oom", "crash", "unsupported"])
        if k == 0: cell(e, c, t, s)
        elif k == 1: drop(e, c, t)
        elif k == 2: e["matrix"].insert(rng.randrange(len(e["matrix"]) + 1), row(c, t, s))
        elif k == 3: e[rng.choice(["toolchain_matches", "sandbox_ok", "protected_digest_matches", "candidate_pins_match", "export_well_formed", "disagreement"])] ^= True
        elif k == 4: e["ledgers"][t] = {"logical": rng.sample(["propext", "Quot.sound", "Classical.choice", "sorryAx", "x"], 2), "execution": rng.choice([[], [], ["extern:f"]])}
        elif k == 5: e["ledgers"].pop(t, None)
        elif k == 6: e["obligations"] = rng.choice([[], [{"target": T, "obligation": "nonvacuous", "satisfied": rng.random() < .5, "detail": ""}] * 2])
        elif k == 7: e["targets_present"] = rng.choice([[], [T], [W], [T, W]])
        else: e["profile"]["digest"] = rng.choice([doc["digest"], "1" * 64])
    return p, e


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["list", "run"])
    for a in ("--repo", "--policy", "--out", "--interp"):
        ap.add_argument(a)
    ap.add_argument("--fuzz", type=int, default=3000)
    a = ap.parse_args()
    if a.mode == "list":
        print(json.dumps({"schema": "rlt-qed-001a/policy-controls/1", "controls": table()}, indent=1)); return 0
    sys.path.insert(0, a.repo)
    from qed_leaf.gate import decide as py, profile as prof_mod
    doc = json.loads(Path(a.repo, "protected/profiles/lean-4.33.1-conleche-pilot.v2.json").read_text())
    tmp = Path(tempfile.mkdtemp())
    codes = {"passed": 0, "failed": 1, "inconclusive": 2}

    def lean(p, e, argv=None, cwd=None):
        (tmp / "p.json").write_text(json.dumps(p)); (tmp / "e.json").write_text(json.dumps(e))
        r = subprocess.run((argv or [a.policy]) + [str(tmp / "p.json"), str(tmp / "e.json")], capture_output=True, text=True, timeout=120, cwd=cwd)
        o = json.loads(r.stdout.strip().splitlines()[-1])["outcome"]
        return o, r.returncode

    def pyth(p, e):
        try:
            return py.explain(p, e)["outcome"]
        except Exception as x:                       # noqa: BLE001  a raised error is a result of its own
            return f"error:{type(x).__name__}"
    rows = []
    for i, g, t, f, req, pred, pair in ops():
        p, e = copy.deepcopy(doc), base(doc)
        f(p, e)
        o, code = lean(p, e)
        r = {"id": i, "group": g, "title": t, "required": req, "predicted_policy": pred, "policy": o, "exit": code, "python": pyth(p, e)}
        if a.interp:
            r["interpreter"] = lean(p, e, ["lake", "env", "lean", "--run", "Main.lean"], a.interp)[0]
        r["exit_consistent"] = code == codes[o] or (code == 3 and o == "inconclusive")
        r["prediction_holds"] = o == pred
        r["requirement_met"] = o in req.split("|")
        r["never_more_permissive"] = r["python"] != "passed" or o == "passed"
        if g == "vacuous":
            q = copy.deepcopy(p); q.pop("digest")
            try:
                prof_mod.pin(q); r["profile_loader"] = "accepts"
            except prof_mod.ProfileError as x:
                r["profile_loader"] = f"refuses: {x}"
        rows.append(r)
    rng = random.Random(SEED)
    fz = {"seed": SEED, "cases": a.fuzz, "outcomes": {}, "policy_vs_model": [], "python_passed_policy_not": [], "python_vs_policy_differences": 0}
    for n in range(a.fuzz):
        p, e = random_case(rng, doc)
        o, code = lean(p, e); m = model(p, e); y = pyth(p, e)
        fz["outcomes"][o] = fz["outcomes"].get(o, 0) + 1
        if o != m or code != codes[o]: fz["policy_vs_model"].append({"n": n, "policy": o, "model": m, "exit": code})
        if y == "passed" and o != "passed": fz["python_passed_policy_not"].append(n)
        fz["python_vs_policy_differences"] += y != o
    res = {"schema": "rlt-qed-001a/policy-results/1", "controls": rows, "fuzz": fz,
           "summary": {"controls": len(rows), "predictions_held": sum(r["prediction_holds"] for r in rows),
                       "requirements_met": sum(r["requirement_met"] for r in rows),
                       "requirements_open": [r["id"] for r in rows if not r["requirement_met"]],
                       "never_more_permissive": all(r["never_more_permissive"] for r in rows) and not fz["python_passed_policy_not"]}}
    Path(a.out).write_text(json.dumps(res, indent=1))
    print(json.dumps(res["summary"], indent=1)); print({k: (len(v) if isinstance(v, list) else v) for k, v in fz.items()})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
