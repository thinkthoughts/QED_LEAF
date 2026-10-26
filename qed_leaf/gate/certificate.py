"""Certificates: in-toto Statement + SLSA v1 provenance, DSSE signing, append-only log.

The Gate emits an in-toto Statement (`predicateType: https://slsa.dev/provenance/v1`)
whose `subject` lists the digests of the candidate snapshot, the protected
snapshot, the import closure, every `.olean`, every export and the evidence.
The predicate records the profile, toolchain, checker binaries and sandbox as
`resolvedDependencies`, and carries the QED_LEAF outcome, verdict matrix and
both trust ledgers as an extension.

Signing is DSSE (Dead Simple Signing Envelope) with Ed25519, using only the
Python standard library's `hashlib`/`hmac` where possible; Ed25519 itself is
implemented here (RFC 8032) so there is no third-party dependency. A profile
whose `signing.required` is true and whose `public_key` matches the signing
key yields `assurance: signed`; otherwise the certificate is
`unsigned-local`, which can never be a high-assurance `passed`.

An append-only log (`certificates/log.jsonl`) records every emission; the log
is never rewritten, only appended.
"""
from __future__ import annotations

import base64
import json
from datetime import datetime, timezone
from pathlib import Path

from . import ed25519
from .hashing import canonical, digest_json

STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
PREDICATE_TYPE = "https://slsa.dev/provenance/v1"
BUILD_TYPE = "https://qedleaf.dev/verify/v1"
DSSE_PAYLOAD_TYPE = "application/vnd.in-toto+json"


def _subject(name: str, digest: str) -> dict:
    return {"name": name, "digest": {"sha256": digest}}


def build_statement(profile: dict, evidence: dict, decision: dict, precheck: dict, manifest: dict,
                    invocation: dict) -> dict:
    art = evidence.get("artifacts", {})
    subjects = [
        _subject("candidate-source", evidence["candidate"]["source_digest"]),
        _subject("import-closure", evidence["candidate"]["import_closure_digest"]),
        _subject("protected-spec", evidence["protected"]["digest"]),
        _subject("evidence", digest_json(_policy_view(evidence))),
    ]
    for module, d in sorted(art.get("olean_digests", {}).items()):
        subjects.append(_subject(f"olean:{module}", d))
    for module, d in sorted(art.get("export_digests", {}).items()):
        subjects.append(_subject(f"export:{module}", d))

    resolved = []
    tc = manifest.get("toolchain", {})
    resolved.append({"uri": profile["toolchain"]["name"], "digest": {"gitCommit": profile["toolchain"]["lean_githash"]}})
    for name, entry in sorted(manifest.get("binaries", {}).items()):
        if entry.get("sha256"):
            resolved.append({"name": name, "digest": {"sha256": entry["sha256"]}})
    resolved.append({"name": "profile", "uri": f"qedleaf:profile:{profile['id']}", "digest": {"sha256": profile["digest"]}})
    for dep in evidence.get("dependencies", []):
        if dep.get("olean_digest"):
            resolved.append({"name": f"dependency:{dep['name']}", "uri": dep.get("url", ""),
                             "digest": {"sha256": dep["olean_digest"], **({"gitCommit": dep["rev"]} if dep.get("rev") else {})}})

    predicate = {
        "buildDefinition": {
            "buildType": BUILD_TYPE,
            "externalParameters": {
                "profile": {"id": profile["id"], "digest": profile["digest"], "assurance_level": profile["assurance_level"]},
                "targets": [t["name"] for t in profile["targets"]],
            },
            "internalParameters": {
                "sandbox": manifest.get("sandbox", {}),
                "capabilities": manifest.get("capabilities", {}),
                "permitted_axioms": profile["permitted_axioms"],
                "permitted_axiom_patterns": profile.get("permitted_axiom_patterns", []),
                "permitted_execution_boundaries": profile["permitted_execution_boundaries"],
                "isolation": evidence.get("isolation", "none"),
            },
            "resolvedDependencies": resolved,
        },
        "runDetails": {
            "builder": {"id": "https://qedleaf.dev/gate", "version": {"gate": invocation.get("gate_version", "")}},
            "metadata": {
                "invocationId": invocation.get("id", ""),
                "startedOn": invocation.get("started_on", ""),
                "finishedOn": invocation.get("finished_on", ""),
            },
        },
    }
    statement = {
        "_type": STATEMENT_TYPE,
        "predicateType": PREDICATE_TYPE,
        "subject": subjects,
        "predicate": predicate,
        # QED_LEAF-specific extension: the decision, the full evidence and the
        # authority that produced the outcome. Kept under a vendor key so the
        # SLSA predicate stays valid.
        "qedleaf": {
            "schema": "qedleaf-certificate/2",
            "outcome": decision["outcome"],
            "authority": decision.get("authority"),
            "policy_binary_digest": decision.get("binary_digest", ""),
            "decision_reasons": decision.get("reasons", []),
            "precheck": precheck,
            "verdict_matrix": evidence.get("matrix", []),
            "ledgers": evidence.get("ledgers", {}),
            "obligations": evidence.get("obligations", []),
            "disagreement": evidence.get("disagreement", False),
            "declared_trust": evidence.get("declared_trust", []),
            "dependencies": evidence.get("dependencies", []),
            "isolation": evidence.get("isolation", "none"),
            "evidence": evidence,
        },
    }
    return statement


def _policy_view(evidence: dict) -> dict:
    view = dict(evidence)
    for volatile in ("results", "resources", "invocation", "disagreements", "environment_problems"):
        view.pop(volatile, None)
    return view


def sign_dsse(statement: dict, private_key_hex: str, key_id: str) -> dict:
    payload = canonical(statement)
    pae = _pae(DSSE_PAYLOAD_TYPE, payload)
    sig = ed25519.sign(bytes.fromhex(private_key_hex), pae)
    return {
        "payloadType": DSSE_PAYLOAD_TYPE,
        "payload": base64.b64encode(payload).decode(),
        "signatures": [{"keyid": key_id, "sig": base64.b64encode(sig).decode()}],
    }


def verify_dsse(envelope: dict, public_key_hex: str) -> bool:
    try:
        payload = base64.b64decode(envelope["payload"])
        pae = _pae(envelope["payloadType"], payload)
        for s in envelope["signatures"]:
            sig = base64.b64decode(s["sig"])
            if ed25519.verify(bytes.fromhex(public_key_hex), pae, sig):
                return True
    except (KeyError, ValueError):
        return False
    return False


def _pae(payload_type: str, payload: bytes) -> bytes:
    # DSSE Pre-Authentication Encoding
    return b"DSSEv1 %d %s %d %s" % (len(payload_type), payload_type.encode(), len(payload), payload)


def emit(output_dir: Path, statement: dict, profile: dict, signing_key_hex: str | None) -> dict:
    """Wrap the statement, sign it if a key is configured and matches the profile, store, log."""
    signed = None
    assurance = "unsigned-local"
    limitations: list[str] = []
    outcome = statement["qedleaf"]["outcome"]
    if profile["signing"]["required"]:
        expected_pub = profile["signing"].get("public_key")
        if not signing_key_hex:
            limitations.append("profile requires signing but no signing key was provided; downgraded to inconclusive")
        else:
            pub = ed25519.public_key(bytes.fromhex(signing_key_hex)).hex()
            if expected_pub and pub != expected_pub:
                limitations.append("signing key does not match the profile's public_key; downgraded to inconclusive")
            else:
                signed = sign_dsse(statement, signing_key_hex, key_id=pub[:16])
                assurance = "signed"
    else:
        limitations.append("unsigned local certificate: advisory, never high assurance")
        if signing_key_hex:
            pub = ed25519.public_key(bytes.fromhex(signing_key_hex)).hex()
            signed = sign_dsse(statement, signing_key_hex, key_id=pub[:16])
            assurance = "signed"
            limitations.pop()

    effective = outcome
    high = profile["assurance_level"] == "high"
    if outcome == "passed" and (assurance != "signed") and (high or profile["signing"]["required"]):
        effective = "inconclusive"
        limitations.append("passed downgraded to inconclusive: high-assurance/ signed certificate required but not signed")

    record = {
        "schema": "qedleaf-certificate/2",
        "effective_outcome": effective,
        "assurance": assurance,
        "statement": statement,
        "envelope": signed,
        "limitations": limitations,
        "reviewer_decision": None,
        "created": datetime.now(timezone.utc).isoformat(),
    }
    from ..store import Store
    store = Store(output_dir)
    cert_id = store.put("certificates", record)
    log = output_dir / "certificates" / "log.jsonl"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"id": cert_id, "outcome": effective, "assurance": assurance,
                                 "profile": profile["id"], "created": record["created"]}, sort_keys=True) + "\n")
    return {"id": cert_id, "record": record, "effective_outcome": effective, "assurance": assurance}


def verify_file(path: Path, public_key_hex: str | None) -> dict:
    """Re-verify a stored certificate: content-address integrity, DSSE signature,
    and that the subject digests still describe the recorded evidence."""
    from ..store import Store
    problems: list[str] = []
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    identity = Path(path).stem
    if digest_json(data) != identity:
        problems.append("content-address mismatch: the certificate file was modified")
    statement = data.get("statement", {})
    # the evidence subject digest must match the embedded evidence
    ev = statement.get("qedleaf", {}).get("evidence", {})
    ev_digest = digest_json(_policy_view(ev))
    subj = {s["name"]: s["digest"]["sha256"] for s in statement.get("subject", []) if "sha256" in s.get("digest", {})}
    if subj.get("evidence") != ev_digest:
        problems.append("evidence subject digest does not match the embedded evidence (evidence tampered)")
    for name in ("candidate-source", "import-closure", "protected-spec"):
        expected = {"candidate-source": ev.get("candidate", {}).get("source_digest"),
                    "import-closure": ev.get("candidate", {}).get("import_closure_digest"),
                    "protected-spec": ev.get("protected", {}).get("digest")}[name]
        if subj.get(name) != expected:
            problems.append(f"subject {name} digest does not match the evidence")
    env = data.get("envelope")
    if env is not None:
        if public_key_hex is None:
            problems.append("certificate is signed but no public key was supplied to verify it")
        elif not verify_dsse(env, public_key_hex):
            problems.append("DSSE signature does not verify")
        else:
            # the signed payload must equal the stored statement
            import base64 as _b64
            if _b64.b64decode(env["payload"]) != canonical(statement):
                problems.append("signed payload does not match the stored statement")
    return {"ok": not problems, "problems": problems, "outcome": data.get("effective_outcome"), "assurance": data.get("assurance")}
