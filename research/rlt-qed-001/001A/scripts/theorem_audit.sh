#!/usr/bin/env bash
# T1-T3: theorem_audit.sh <repo> <registry-dir> <out-dir> <4.33.1|4.35.0>
set -uo pipefail
REPO=$1; REG=$2; OUT=$3; V=$4; TC=leanprover/lean4:v$V; mkdir -p "$OUT"; W=$(mktemp -d)
cp -r "$REPO/policy/." "$W"; rm -rf "$W/.lake"; echo "$TC" > "$W/lean-toolchain"; cp "$REG/../scripts/AuditAll.lean" "$W/"; cd "$W"
export ELAN_TOOLCHAIN=$TC
st() { echo "$1=$2" | tee -a "$OUT/status-$V.txt"; }
: > "$OUT/status-$V.txt"
lake build > "$OUT/build-$V.log" 2>&1; st build $?
sha256sum .lake/build/bin/qedleaf-policy | cut -d' ' -f1 > "$OUT/policy-exe-$V.sha256"
lake env lean AuditAll.lean > "$OUT/audit-all-$V.txt" 2>&1; st audit_all $?
lake env lean PolicyAxioms.lean > "$OUT/audit-upstream-$V.txt" 2>&1; st audit_upstream $?
python3 - "$REG/theorems.json" "$OUT/audit-all-$V.txt" "$OUT/audit-upstream-$V.txt" "$OUT/audit-$V.json" <<'P'
import json, re, sys
reg = json.load(open(sys.argv[1])); s = " ".join(open(sys.argv[2]).read().split())
got = {m[0].split(".")[-1]: [x for x in m[1].replace(" ", "").split(",") if x] for m in re.findall(r"THEOREM (\S+) AXIOMS #?\[([^\]]*)\]", s)}
n = int(re.search(r"COUNT (\d+)", s)[1])
up = sorted(set(re.findall(r"'QEDLeaf\.(\w+)' (?:depends|does)", open(sys.argv[3]).read())))
r = {"count": n, "names_match": sorted(got) == reg["theorems"], "extra": sorted(set(got) - set(reg["theorems"])), "missing": sorted(set(reg["theorems"]) - set(got)),
     "axioms_permitted": all(set(a) <= set(reg["permitted_axioms"]) for a in got.values()), "axioms": got, "upstream_audit_file_names": up, "upstream_audit_file_omits": sorted(set(got) - set(up))}
json.dump(r, open(sys.argv[4], "w"), indent=1); print(n, r["names_match"], r["axioms_permitted"], len(up))
sys.exit(not (n == reg["count"] and r["names_match"] and r["axioms_permitted"]))
P
st registry_check $?
lake env leanchecker --fresh QEDLeafPolicy.Theorems > "$OUT/leanchecker-$V.log" 2>&1; st leanchecker_fresh $?
if [ "$V" = 4.35.0 ]; then
  NAMES=$(python3 -c "import json;print(' '.join('QEDLeaf.'+t for t in json.load(open('$REG/theorems.json'))['theorems']))")
  X=$OUT/theorems.export.ndjson
  lake env leanexport QEDLeafPolicy.Theorems -- $NAMES > "$X" 2> "$OUT/export.err"; st export $?
  B=$(dirname "$(elan which lean)")
  "$B/con-leche" --verified --jobs=2 "$X" > "$OUT/con-leche.log" 2>&1; st con_leche $?
  "$B/con-ron" --verified --jobs=2 "$X" > "$OUT/con-ron.log" 2>&1; st con_ron $?
  echo "{\"export_file_path\":\"$X\",\"permitted_axioms\":[\"propext\",\"Quot.sound\",\"Classical.choice\"],\"unpermitted_axiom_hard_error\":false,\"nat_extension\":true,\"string_extension\":true,\"print_success_message\":true}" > "$W/n.json"
  "$B/nanoda_bin" "$W/n.json" > "$OUT/nanoda.log" 2>&1; st nanoda $?
  "$B/lean4lean" --import "$X" > "$OUT/lean4lean.log" 2>&1; st lean4lean $?
  sha256sum "$X" | cut -d' ' -f1 > "$OUT/export.sha256"; gzip -nf "$X"
fi
rm -rf "$W"
