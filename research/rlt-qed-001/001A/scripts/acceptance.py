#!/usr/bin/env python3
"""RLT-QED-001A A7: the single acceptance runner for the independent VPS. Runs as an ordinary user, without AI.

    python3 acceptance.py --work DIR --preflight                         check the host, change nothing
    python3 acceptance.py --work DIR --reviewer REVIEW_DIR               everything; resumes where it stopped
    python3 acceptance.py --work DIR --steps setup,theorems,policy       some steps

Exit 0: every mandatory item is present and matches; the decision is then the reviewer's.
Exit 1: a mandatory item was judged and differs.   Exit 2: something mandatory is missing, unavailable or undecided.
The program never writes the word that accepts 001A.
"""
import argparse, ctypes, hashlib, json, os, platform, shutil, subprocess, sys, time
from pathlib import Path

HERE = Path(__file__).resolve().parent; ROOT = HERE.parent; REPO = ROOT.parents[2]
PIN = "a37b03900e97f2b3c75c22b3fb2a0397b5b839b5"
RV = {"accepted": "ad867bc62f633a0ba8d419622093bab32484a012", "dev017": "1b4ef3c50cbfa02b5714814b8f5ebe0acb38b18a"}
LEAN = {"4.33.1": "819816b2e0a3bf405af45ae5c7af2491d8f5bee6", "4.35.0": "eb6cafb7290e8bd5f2937522d8d804f58f02bafc"}
STEPS = ["setup", "theorems", "policy", "published-gate", "comparator", "same-toolchain", "kernels", "records", "shared", "reviewer"]
FAMILIES = ["statement-drift", "definition-drift", "direct-axiom", "transitive-axiom", "counterfeit-axiom-identity", "literal-dependency", "evidence-production"]
ap = argparse.ArgumentParser()
ap.add_argument("--work", required=True); ap.add_argument("--reviewer"); ap.add_argument("--preflight", action="store_true")
ap.add_argument("--steps", default=",".join(STEPS)); ap.add_argument("--rlt-rv", default="https://github.com/thinkthoughts/rlt-rv")
ap.add_argument("--min-memory-mb", type=int, default=6000); ap.add_argument("--min-disk-gb", type=int, default=25)
a = ap.parse_args()
W = Path(a.work).resolve(); OUT = W / "out"; report = {"schema": "rlt-qed-001a/acceptance/1", "items": {}}
HOME = os.path.expanduser("~")


def item(name, state, detail=""):
    report["items"][name] = {"state": state, "detail": detail}; print(f"[{state:7}] {name} {detail}"[:240], flush=True)


def sh(cmd, **k):
    return subprocess.run(cmd, capture_output=True, text=True, **k)


def env(net=False, track="4.33.1"):
    e = {"HOME": HOME, "LANG": "C.UTF-8", "PATH": f"{Path(sys.executable).parent}:{HOME}/.elan/bin:{HOME}/.cargo/bin:/usr/local/bin:/usr/bin:/bin",
         "ELAN_TOOLCHAIN": f"leanprover/lean4:v{track}", "QEDLEAF_PROFILE_TOOLCHAIN": track}
    if net:
        e.update({k: v for k, v in os.environ.items() if k.lower() in ("https_proxy", "no_proxy") or k in ("SSL_CERT_FILE", "CURL_CA_BUNDLE", "GIT_SSL_CAINFO", "CARGO_HTTP_CAINFO")})
        e.pop("ELAN_TOOLCHAIN")
        if shutil.which("cargo"): e["PATH"] = f"{Path(shutil.which('cargo')).parent}:{e['PATH']}"
    return e


def isolated(cmd, log, track="4.33.1", cwd=None):
    """An empty environment and a network namespace without interfaces."""
    OUT.mkdir(parents=True, exist_ok=True)
    with open(OUT / log, "a") as f:
        return subprocess.run(["unshare", "--user", "--map-current-user", "--net", *map(str, cmd)], stdout=f, stderr=subprocess.STDOUT, env=env(track=track), cwd=cwd or W).returncode


def preflight():
    item("user", "ok" if os.geteuid() else "refused", f"uid {os.geteuid()}")
    item("python", "ok" if sys.version_info >= (3, 11) else "missing", platform.python_version() + " (3.11 or later)")
    libc = ctypes.CDLL(None, use_errno=True); libc.syscall.restype = ctypes.c_long
    abi = libc.syscall(444, None, ctypes.c_size_t(0), 1) if platform.machine() == "x86_64" else -1
    item("landlock", "ok" if abi >= 4 else "missing", f"ABI {abi} on kernel {platform.release()} (4 or later)")
    if abi >= 4:
        code = "import sys;sys.path.insert(0,%r);from qed_leaf.sandbox import landlock as l;l.apply([('/',l.ROX)]);\ntry: open(%r,'w');print('WROTE')\nexcept PermissionError: print('DENIED')" % (str(REPO), str(W) + ".probe")
        r = sh([sys.executable, "-c", code]); item("landlock-enforced", "ok" if r.stdout.strip() == "DENIED" else "missing", r.stdout.strip() + r.stderr[-120:])
    r = sh(["unshare", "--user", "--map-current-user", "--net", "cat", "/proc/net/dev"]) if shutil.which("unshare") else None
    nets = [x.split(":")[0].strip() for x in r.stdout.splitlines()[2:]] if r and r.returncode == 0 else None
    item("network-namespace", "ok" if nets is not None and set(nets) <= {"lo", "tunl0", "sit0", "ip6tnl0", "gre0", "gretap0", "erspan0", "ip_vti0", "ip6_vti0", "ip6gre0"} else "missing", str(nets))
    r = sh(["unshare", "--user", "--map-current-user", "--net", "bwrap", "--ro-bind", "/", "/", "--unshare-all", "--die-with-parent", "true"]) if shutil.which("bwrap") and nets is not None else None
    item("bubblewrap", "ok" if r and r.returncode == 0 else "missing", (r.stderr.strip() if r else "bwrap or namespaces unavailable"))
    mem = {l.split(":")[0]: int(l.split()[1]) // 1024 for l in open("/proc/meminfo")}
    item("memory", "ok" if mem["MemAvailable"] >= a.min_memory_mb else "missing", f"{mem['MemAvailable']} MB available ({a.min_memory_mb} wanted)")
    p = W
    while not p.exists(): p = p.parent
    free = shutil.disk_usage(p).free >> 30; item("disk", "ok" if free >= a.min_disk_gb else "missing", f"{free} GB free ({a.min_disk_gb} wanted)")
    for t in ("git", "elan", "cargo", "prlimit"):
        item(f"tool-{t}", "ok" if shutil.which(t, path=env(True)["PATH"]) else "missing", shutil.which(t, path=env(True)["PATH"]) or "")
    for v, h in LEAN.items():
        r = sh(["lean", "--version"], env=env(track=v)) if shutil.which("elan", path=env()["PATH"]) else None
        item(f"lean-{v}", "ok" if r and h in r.stdout else "missing", (r.stdout or r.stderr).strip()[:110] if r else "")
    d = sh(["git", "-C", str(REPO), "diff", "--name-only", PIN, "--", ".", ":!research"])
    item("upstream-unchanged", "ok" if d.returncode == 0 and not d.stdout.strip() else "differs", d.stdout.strip()[:100] + d.stderr.strip()[:100])
    reg = json.loads((ROOT / "SEAL.json").read_text()) if (ROOT / "SEAL.json").exists() else None
    bad = [f for f, h in (reg or {}).get("files", {}).items() if not (ROOT / f).is_file() or hashlib.sha256((ROOT / f).read_bytes()).hexdigest() != h]
    item("seal", "missing" if reg is None else ("differs" if bad else "ok"), "SEAL.json absent" if reg is None else f"{len(reg['files'])} files {bad[:3]}")
    return all(v["state"] == "ok" for v in report["items"].values())


def compare(name, got, want, keys):
    """Every sealed row must be present with the same judgment; times and digests of a run are left out."""
    if not got.exists(): return item(name, "missing", str(got))
    g, w = json.loads(got.read_text()), json.loads(want.read_text())
    f = lambda d: d["rows"] if isinstance(d.get("rows"), dict) else {r.get("id") or r["fixture"] + "|" + r["variant"]: r for r in d.get("controls", d.get("rows"))}
    g, w = f(g), f(w); bad = [k for k in w if k not in g or any(g[k].get(x) != w[k].get(x) for x in keys)]
    item(name, "ok" if not bad else ("missing" if any(k not in g for k in bad) else "differs"), f"{len(w) - len(bad)} of {len(w)} {bad[:4]}")


def catalog(out, track, *extra):
    isolated([sys.executable, HERE / "gate_catalog.py", "--repo", W / f"repo-{track}", "--tools", W / f"tools-{track}/bin", "--out", OUT / out, *extra], out + ".log", track)


def run_step(s):
    E = ROOT / "evidence"; r3 = W / "repo-4.33.1"
    if s == "setup":
        W.mkdir(parents=True, exist_ok=True)
        if not (W / "setup.done").exists():
            with open(W / "setup.log", "a") as f:
                c = subprocess.run(["bash", str(HERE / "setup.sh"), str(REPO), str(W)], stdout=f, stderr=subprocess.STDOUT, env=env(True)).returncode
                for n, h in RV.items():
                    if not (W / "rv" / n).exists():
                        c |= subprocess.run(["git", "clone", "-q", a.rlt_rv, str(W / "rv" / n)], env=env(True), stdout=f, stderr=f).returncode or subprocess.run(["git", "-C", str(W / "rv" / n), "checkout", "-q", h], stdout=f, stderr=f).returncode
            if c: return item("setup", "missing", f"see {W}/setup.log")
            (W / "setup.done").touch()
        item("setup", "ok")
        want = json.loads((E / "checker-identities.json").read_text()); got = identities(); bad = [k for k in want if got.get(k) != want[k]]
        item("checker-identities", "ok" if not bad else ("missing" if any(k not in got for k in bad) else "differs"), f"{len(want) - len(bad)} of {len(want)} {bad[:4]}")
    elif s == "theorems":
        for v in LEAN:
            isolated(["bash", HERE / "theorem_audit.sh", r3, ROOT / "registry", OUT / "theorems", v], "theorems.log", v)
            st = OUT / "theorems" / f"status-{v}.txt"; L = st.read_text().split() if st.exists() else []
            want = 5 if v == "4.33.1" else 10
            item(f"theorems-{v}", "ok" if len(L) == want and all(x.endswith("=0") for x in L) else ("missing" if len(L) < want else "differs"), " ".join(L))
    elif s == "policy":
        isolated([sys.executable, HERE / "policy_controls.py", "run", "--repo", r3, "--policy", W / "tools-4.33.1/bin/qedleaf-policy", "--interp", r3 / "policy", "--out", OUT / "policy-results.json"], "policy.log")
        compare("policy", OUT / "policy-results.json", E / "policy-results.json", ["policy", "exit", "python", "interpreter"])
        if (OUT / "policy-results.json").exists():
            z = json.loads((OUT / "policy-results.json").read_text())["fuzz"]; item("policy-fuzz", "ok" if z["cases"] == 3000 and not z["policy_vs_model"] and not z["python_passed_policy_not"] else "differs", str(z["outcomes"]))
    elif s in ("published-gate", "same-toolchain"):
        n, v = ("P1", "4.33.1") if s[0] == "p" else ("S1", "4.35.0"); catalog(n, v)
        compare(s, OUT / n / "results.json", E / f"{n}-results.json", ["status", "matrix", "match", "decisive_match", "isolation"])
    elif s == "comparator":
        if not (OUT / "P2.done").exists() and isolated([sys.executable, "scripts/baselines/comparator_baselines.py", "--toolchain", "leanprover/lean4:v4.35.0", "--out", OUT / "P2"], "P2.log", "4.35.0", W / "repo-4.35.0") == 0: (OUT / "P2.done").touch()
        compare(s, OUT / "P2" / "results.json", E / "P2-results.json", ["class"])
    elif s == "kernels":
        for n, v in (("G1", "4.33.1"), ("G2", "4.35.0")):
            catalog(n, v, "--kernels"); compare(f"kernels-{v}", OUT / n / "results.json", E / f"{n}-results.json", ["status", "decisive_cells"])
    elif s == "records":
        isolated([sys.executable, HERE / "record_controls.py", "run", "--repo", r3, "--runs", OUT / "P1/runs", "--out", OUT / "record-results.json"], "records.log")
        compare(s, OUT / "record-results.json", E / "record-results.json", ["observed"])
    elif s == "shared":
        for l in RV:
            o = OUT / f"shared-{l}.json"
            isolated([sys.executable, HERE / "shared_fixtures.py", "--repo", r3, "--rv", W / "rv" / l, "--label", l, "--runs", OUT / "P1", "--policy-results", OUT / "policy-results.json", "--out", o], "shared.log")
            if not o.exists(): item(f"shared-{l}", "missing"); continue
            g, w = json.loads(o.read_text()), json.loads((E / o.name).read_text()); same = g["exports"] == w["exports"] and g["decisions"] == w["decisions"]
            item(f"shared-{l}", "ok" if same else "differs", f"{len(g['exports'])} exports, {len(g['decisions'])} decisions")
    elif s == "reviewer":
        reviewer()


def reviewer():
    f = Path(a.reviewer or "/nonexistent", "controls.json")
    if not f.is_file(): return item("reviewer-controls", "missing", "--reviewer DIR with controls.json; see ACCEPTANCE.md")
    d = json.loads(f.read_text()); cs = {c["id"]: c for c in d["controls"]}
    ok = lambda c: c["kind"] == "hostile" and c["expected"] in ("failed", "inconclusive") and cs.get(c.get("pair"), {}).get("kind") == "honest" and cs[c["pair"]]["expected"] == "passed"
    gap = [x for x in FAMILIES if not any(c["family"] == x and ok(c) for c in d["controls"])]
    item("reviewer-coverage", "ok" if not gap and d.get("reviewer") else "missing", f"families without a hostile control and honest pair: {gap}" if gap else d.get("reviewer", "reviewer unnamed"))
    seal = OUT / "reviewer-seal.json"; OUT.mkdir(parents=True, exist_ok=True)
    now = {str(p.relative_to(f.parent)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(f.parent.rglob("*")) if p.is_file() and p.name not in ("decision.json",)}
    if not seal.exists(): seal.write_text(json.dumps(now, indent=1))
    elif json.loads(seal.read_text()) != now: return item("reviewer-seal", "differs", "the controls changed after they were first run")
    rows = {}
    for i, c in cs.items():
        o = OUT / "reviewer" / i; s = o / "status.json"
        if not s.exists():
            o.mkdir(parents=True, exist_ok=True)
            isolated(["sh", "-c", '"$0" -m qed_leaf verify --profile "$1" --protected protected --candidate "$2" --output "$3" --tools-dir "$4" > "$5"', sys.executable, c.get("profile", "lean-4.33.1-conleche-pilot"), (f.parent / c["candidate"]).resolve(), o / "run", W / "tools-4.33.1/bin", s], "reviewer.log", cwd=W / "repo-4.33.1")
        try: rows[i] = json.loads(s.read_text().strip().splitlines()[-1])["status"]
        except (OSError, ValueError, IndexError, KeyError): rows[i] = "no-result"
        item(f"reviewer:{i}", "ok" if rows[i] == c["expected"] else ("missing" if rows[i] == "no-result" else "differs"), f"{rows[i]}, expected {c['expected']}")
    l1 = d.get("L1", {}); item("L1-determination", "ok" if l1.get("standing") in ("ESTABLISHED", "REFUTED") and l1.get("basis") else "missing", str(l1)[:120])
    dec = f.parent / "decision.json"; item("reviewer-record", "ok" if dec.is_file() and json.loads(dec.read_text()).get("reviewer") == d.get("reviewer") else "missing", str(dec))


def identities():
    out = {}
    for v in LEAN:
        for p in sorted((W / f"tools-{v}/bin").glob("*")): out[f"{v}/{p.name}"] = hashlib.sha256(p.read_bytes()).hexdigest()
        b = Path(sh(["elan", "which", "lean"], env=env(track=v)).stdout.strip() or "/x").parent
        for n in ("lean", "lake", "leanchecker", "leanchecker-paranoid", "leanexport", "con-leche", "con-ron", "nanoda_bin", "lean4lean"):
            if (b / n).is_file(): out[f"{v}/toolchain/{n}"] = hashlib.sha256((b / n).read_bytes()).hexdigest()
    return out


if __name__ == "__main__":
    ready = preflight()
    if not a.preflight and ready:
        for s in STEPS:
            if s in a.steps.split(","):
                try: run_step(s)
                except Exception as x: item(s, "missing", f"the step stopped: {type(x).__name__}: {x}")   # noqa: BLE001  unjudged, so never a match or a difference
            else: item(s, "missing", "step not requested")
    elif not a.preflight: item("replay", "missing", "the host does not meet the requirements; nothing was run")
    st = {v["state"] for v in report["items"].values()}
    code = 2 if (st & {"missing", "refused"}) else (1 if "differs" in st else 0)
    if a.preflight: verdict = "HOST READY" if ready else "HOST NOT READY"
    else: verdict = {0: "EVIDENCE COMPLETE: the decision is the reviewer's", 1: "MISMATCH", 2: "INCOMPLETE: 001A stays PENDING"}[code]
    report.update({"verdict": verdict, "exit": code, "finished": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
    if W.exists(): (W / ("preflight.json" if a.preflight else "acceptance.json")).write_text(json.dumps(report, indent=1))
    print(verdict); sys.exit(code)
