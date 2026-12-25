#!/usr/bin/env python3
"""seal.py write | check — SHA-256 of every file of 001A, in SEAL.json."""
import hashlib, json, sys
from pathlib import Path
R = Path(__file__).resolve().parent.parent
now = {str(p.relative_to(R)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(R.rglob("*")) if p.is_file() and p.name != "SEAL.json" and "__pycache__" not in p.parts}
S = R / "SEAL.json"
if sys.argv[1:] == ["write"]:
    S.write_text(json.dumps({"schema": "rlt-qed-001a/seal/1", "status": "PENDING", "files": now}, indent=1) + "\n"); print(len(now), "files")
else:
    ok = json.loads(S.read_text())["files"] == now; print("SEAL OK" if ok else "SEAL DIFFERS"); sys.exit(not ok)
