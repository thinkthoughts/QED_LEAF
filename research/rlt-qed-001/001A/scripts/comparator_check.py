#!/usr/bin/env python3
"""P2: comparator_check.py <registry/comparator-predictions.json> <results.json> <out.json> — cell-by-cell check."""
import json, sys
pred = json.load(open(sys.argv[1]))["cells"]; rows = json.load(open(sys.argv[2]))["rows"]
got = {(r["fixture"], r["variant"]): r for r in rows}
want = {(f, v): c for f, m in pred.items() for v, c in m.items()}
dev = [{"fixture": f, "variant": v, "predicted": c, "observed": got.get((f, v), {}).get("class", "absent")} for (f, v), c in want.items() if got.get((f, v), {}).get("class", "absent") not in c]
extra = sorted(map(list, set(got) - set(want)))
json.dump({"registered": len(want), "observed": len(got), "matches": len(want) - len(dev), "deviations": dev, "unregistered": extra}, open(sys.argv[3], "w"), indent=1)
print(len(want), len(got), "matches", len(want) - len(dev), dev, extra); sys.exit(bool(dev or extra))
