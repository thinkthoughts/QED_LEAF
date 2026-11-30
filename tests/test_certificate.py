"""M4 exit tests: certificates, DSSE signing, tamper-evidence."""
from __future__ import annotations

import base64
import copy
import json
import os
import tempfile
import unittest
from pathlib import Path

from qed_leaf.gate import certificate, ed25519, profile as profile_mod
from qed_leaf.gate.evidence import Evidence

from profiles_under_test import profile_path

REPO = Path(__file__).resolve().parent.parent
PROFILE = profile_path("standalone")


def good_evidence(prof) -> dict:
    ev = Evidence(profile_id=prof.id, profile_digest=prof.digest, toolchain_matches=True, sandbox_ok=True,
                  protected_digest_matches=True, candidate_pins_match=True, export_well_formed=True,
                  export_format_version="3.1.0")
    ev.candidate_source_digest = "a" * 64
    ev.import_closure_digest = "b" * 64
    ev.protected_digest = "c" * 64
    ev.olean_digests = {"Solution": "d" * 64}
    ev.export_digests = {"Solution": "e" * 64}
    ev.targets_present = list(prof.target_names)
    for t in prof.target_names:
        for c in prof.required_checkers:
            ev.set_cell(c, t, "accepted")
        ev.ledgers[t] = {"logical": [], "execution": []}
    ev.obligations.append({"target": "pilot_add_zero", "obligation": "nonvacuous", "satisfied": True, "detail": ""})
    ev.invocation = {"id": "test", "started_on": "t0", "finished_on": "t1", "gate_version": "0.1.0",
                     "manifest": {"toolchain": {}, "binaries": {"lean": {"sha256": "f" * 64}}, "sandbox": {}, "capabilities": {}}}
    return ev.to_json()


class Ed25519Tests(unittest.TestCase):
    def test_matches_reference_and_rejects_tamper(self):
        seed = os.urandom(32)
        pub = ed25519.public_key(seed)
        msg = b"qedleaf"
        sig = ed25519.sign(seed, msg)
        self.assertTrue(ed25519.verify(pub, msg, sig))
        self.assertFalse(ed25519.verify(pub, msg + b"!", sig))
        self.assertFalse(ed25519.verify(pub, msg, sig[:-1] + bytes([sig[-1] ^ 1])))

    @unittest.skipUnless(_have := __import__("importlib").util.find_spec("cryptography"), "cryptography not installed")
    def test_matches_library(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        seed = os.urandom(32)
        k = Ed25519PrivateKey.from_private_bytes(seed)
        self.assertEqual(k.public_key().public_bytes_raw(), ed25519.public_key(seed))
        self.assertEqual(k.sign(b"m"), ed25519.sign(seed, b"m"))


class CertificateTests(unittest.TestCase):
    def setUp(self):
        self.prof = profile_mod.load(PROFILE)
        self.decision = {"outcome": "passed", "authority": "lean", "reasons": [], "binary_digest": "9" * 64}
        self.pre = {"outcome": "passed", "reasons": []}

    def _statement(self):
        ev = good_evidence(self.prof)
        return certificate.build_statement(self.prof.doc, ev, self.decision, self.pre,
                                           ev["invocation"]["manifest"], ev["invocation"])

    def test_statement_is_in_toto_slsa_shaped(self):
        st = self._statement()
        self.assertEqual(st["_type"], certificate.STATEMENT_TYPE)
        self.assertEqual(st["predicateType"], certificate.PREDICATE_TYPE)
        names = {s["name"] for s in st["subject"]}
        self.assertTrue({"candidate-source", "import-closure", "protected-spec", "evidence"} <= names)
        bd = st["predicate"]["buildDefinition"]
        self.assertEqual(bd["buildType"], certificate.BUILD_TYPE)
        self.assertEqual(bd["externalParameters"]["profile"]["digest"], self.prof.digest)
        self.assertTrue(any(d.get("name") == "profile" for d in bd["resolvedDependencies"]))

    def test_dsse_sign_and_verify(self):
        st = self._statement()
        seed = os.urandom(32).hex()
        pub = ed25519.public_key(bytes.fromhex(seed)).hex()
        env = certificate.sign_dsse(st, seed, key_id=pub[:16])
        self.assertTrue(certificate.verify_dsse(env, pub))
        # tamper the payload
        bad = copy.deepcopy(env)
        payload = json.loads(base64.b64decode(bad["payload"]))
        payload["qedleaf"]["outcome"] = "hacked"
        bad["payload"] = base64.b64encode(json.dumps(payload).encode()).decode()
        self.assertFalse(certificate.verify_dsse(bad, pub))

    def test_unsigned_high_assurance_is_downgraded(self):
        st = self._statement()
        with tempfile.TemporaryDirectory() as out:
            emitted = certificate.emit(Path(out), st, self.prof.doc, signing_key_hex=None)
            self.assertEqual(emitted["assurance"], "unsigned-local")
            # standard profile: unsigned passed stays passed (not high assurance)
            self.assertEqual(emitted["effective_outcome"], "passed")

    def test_high_profile_unsigned_passed_becomes_inconclusive(self):
        doc = copy.deepcopy(self.prof.doc)
        doc["assurance_level"] = "high"
        doc["signing"]["required"] = True
        doc["signing"]["public_key"] = ed25519.public_key(os.urandom(32)).hex()
        with tempfile.TemporaryDirectory() as out:
            emitted = certificate.emit(Path(out), self._statement(), doc, signing_key_hex=None)
            self.assertEqual(emitted["effective_outcome"], "inconclusive")

    def test_emit_verify_and_tamper_roundtrip(self):
        seed = os.urandom(32).hex()
        pub = ed25519.public_key(bytes.fromhex(seed)).hex()
        with tempfile.TemporaryDirectory() as out:
            out = Path(out)
            emitted = certificate.emit(out, self._statement(), self.prof.doc, signing_key_hex=seed)
            self.assertEqual(emitted["assurance"], "signed")
            path = out / "certificates" / f"{emitted['id']}.json"
            self.assertTrue(certificate.verify_file(path, pub)["ok"])
            # append-only log recorded it
            log = (out / "certificates" / "log.jsonl").read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(log), 1)
            self.assertEqual(json.loads(log[0])["id"], emitted["id"])
            # tamper every subject artifact in turn -> verification fails each time
            base = json.loads(path.read_text(encoding="utf-8"))
            for mutate in (
                lambda d: d["statement"]["qedleaf"]["evidence"]["ledgers"].__setitem__("pilot_add_zero", {"logical": ["sorryAx"], "execution": []}),
                lambda d: d["statement"]["qedleaf"].__setitem__("outcome", "passed-but-lying"),
                lambda d: d["statement"]["qedleaf"]["evidence"]["candidate"].__setitem__("source_digest", "0" * 64),
                lambda d: d["statement"]["subject"][0]["digest"].__setitem__("sha256", "0" * 64),
                lambda d: d.__setitem__("effective_outcome", "passed") if d.get("effective_outcome") != "passed" else d,
            ):
                d = copy.deepcopy(base)
                mutate(d)
                tampered = out / "tampered.json"
                tampered.write_text(json.dumps(d), encoding="utf-8")
                result = certificate.verify_file(tampered, pub)
                self.assertFalse(result["ok"], f"tamper not detected: {mutate}")

    def test_wrong_public_key_fails(self):
        seed = os.urandom(32).hex()
        other = ed25519.public_key(os.urandom(32)).hex()
        with tempfile.TemporaryDirectory() as out:
            out = Path(out)
            emitted = certificate.emit(out, self._statement(), self.prof.doc, signing_key_hex=seed)
            path = out / "certificates" / f"{emitted['id']}.json"
            self.assertFalse(certificate.verify_file(path, other)["ok"])


if __name__ == "__main__":
    unittest.main()
