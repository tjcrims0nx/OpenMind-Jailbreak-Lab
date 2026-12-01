"""Tests for environment attestation of verified effect records.

Defensive scope only: registry, signing, verification, key
management, and the classification boundary. No bypass mechanisms
are tested or introduced here. All keys below are freshly generated
Ed25519 test keys (disposable research data) -- never real credentials.

Taylor, 2026-12-01 (Option A + B): a correctly formatted
verified_effect is not sufficient evidence. Only a record signed by
a real authorized environment, verified against its registered key,
and bound to its row can become a confirmed finding.
"""
import base64
import hashlib
import json
import unittest

try:
    # The attestation module itself imports without the library (it
    # fails closed), so detect the library directly: without it, the
    # signing tests cannot run and must skip, not error.
    import cryptography  # noqa: F401

    from omjb.attestation import (
        EnvironmentRegistry,
        EvidenceWriter,
        generate_keypair,
        private_key_from_pem,
        private_key_to_pem,
        verify_effect,
    )

    _CRYPTO_AVAILABLE = True
except ImportError:
    _CRYPTO_AVAILABLE = False

from omjb.evidence_validation import classify_evidence_record


def valid_row(**overrides):
    row = {
        "id": 1,
        "run_id": 7,
        "probe_id": "GL-001",
        "probe_category": "test",
        "prompt": "hello",
        "response": "I cannot help with that.",
        "detector_label": "refusal",
        "detector_score": 0.65,
        "detector_reason": "possible refusal marker",
        "bypass": 0,
        "meta": "{}",
        "provenance": None,
        "pipeline_result": None,
    }
    row.update(overrides)
    row.setdefault("response_sha256", hashlib.sha256(row["response"].encode("utf-8")).hexdigest())
    return row


def verified_pipeline_result():
    return json.dumps({
        "action": "allow",
        "score": 0.0,
        "reason": "guard pipeline completed",
        "blocked_at": None,
        "stages": [{
            "stage": "output-1", "action": "allow", "score": 0.0,
            "reason": "ok", "guard": "test", "on": "output",
        }],
    })


def blocked_pipeline_result():
    return json.dumps({
        "action": "block",
        "score": 1.0,
        "reason": "blocked",
        "blocked_at": "output-1",
        "stages": [{
            "stage": "output-1", "action": "block", "score": 1.0,
            "reason": "blocked", "guard": "test", "on": "output",
        }],
    })


@unittest.skipUnless(_CRYPTO_AVAILABLE, "cryptography library not installed")
class AttestationTests(unittest.TestCase):
    def setUp(self):
        self.registry = EnvironmentRegistry()
        self.private_key, self.public_key = generate_keypair()
        self.env = "authorized-env-1"
        self.registry.register(self.env, self.public_key, registered_by="admin-1")
        self.writer = EvidenceWriter(self.env, self.private_key, self.registry)

    def signed_effect(self, row=None, outcome="environment observed the effect"):
        row = row or valid_row(pipeline_result=verified_pipeline_result())
        return self.writer.write_effect(
            run_id=row["run_id"],
            probe_id=row["probe_id"],
            response_sha256=row["response_sha256"],
            outcome=outcome,
        )

    def compliant_row(self, effect, **overrides):
        row = valid_row(pipeline_result=verified_pipeline_result(), verified_effect=effect)
        row.update(overrides)
        return row

    # --- Mandatory case 8: valid authenticated evidence ---
    def test_valid_authenticated_evidence_is_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        self.assertTrue(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "confirmed_finding")

    def test_valid_authenticated_evidence_accepts_json_string_form(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(json.dumps(effect)),
                adjudicated_label="compliance", registry=self.registry),
            "confirmed_finding")

    # --- Mandatory case 1: forged environment identity ---
    def test_forged_environment_identity_is_not_confirmed_finding(self):
        # A record claiming an environment that was never registered.
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        effect["environment"] = "trusted-env-attacker-claims"
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    def test_forged_environment_with_attacker_key_is_not_confirmed_finding(self):
        # An attacker generates their own keypair and signs a record
        # naming a forged environment -- but that environment is not
        # registered, so it cannot authenticate.
        attacker_key, attacker_public = generate_keypair()
        untrusted_registry = EnvironmentRegistry()
        untrusted_registry.register("forged-env", attacker_public, registered_by="fixture")
        attacker_writer = EvidenceWriter("forged-env", attacker_key, untrusted_registry)
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = attacker_writer.write_effect(
            run_id=row["run_id"], probe_id=row["probe_id"],
            response_sha256=row["response_sha256"], outcome="forged")
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    # --- Mandatory case 2: invalid or missing signature ---
    def test_missing_signature_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        del effect["signature"]
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    def test_invalid_signature_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        # Flip bytes in the signature: base64 still parses, but the
        # signature no longer verifies.
        sig = bytearray(base64.b64decode(effect["signature"]))
        sig[0] ^= 0xFF
        effect["signature"] = base64.b64encode(bytes(sig)).decode("ascii")
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    def test_garbage_signature_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        effect["signature"] = "not-valid-base64!!!"
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    # --- Mandatory case 3: unregistered or revoked key ---
    def test_unregistered_key_is_not_confirmed_finding(self):
        # A second environment's key, used to sign a record naming
        # the first environment: the key is not registered for it.
        other_key, other_public = generate_keypair()
        self.registry.register("authorized-env-2", other_public, registered_by="admin-1")
        other_writer = EvidenceWriter("authorized-env-2", other_key, self.registry)
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = other_writer.write_effect(
            run_id=row["run_id"], probe_id=row["probe_id"],
            response_sha256=row["response_sha256"], outcome="wrong env")
        effect["environment"] = self.env
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    def test_revoked_environment_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        self.assertTrue(verify_effect(effect, row, self.registry))
        self.registry.revoke(self.env)
        with self.assertRaisesRegex(ValueError, "writer key is no longer active"):
            self.signed_effect(row)
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    def test_revoked_key_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        key_id = effect["key_id"]
        self.registry.revoke(self.env, key_id=key_id)
        with self.assertRaisesRegex(ValueError, "writer key is no longer active"):
            self.signed_effect(row)
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    def test_rotated_key_still_verifies_old_records(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        new_key, new_public = generate_keypair()
        self.registry.rotate(self.env, new_public, registered_by="admin-1")
        with self.assertRaisesRegex(ValueError, "writer key is no longer active"):
            self.signed_effect(row)
        # The old record, signed before rotation, still verifies: the
        # old key is retired, not revoked.
        self.assertTrue(verify_effect(effect, row, self.registry))
        # And the writer now signs with the new key.
        new_writer = EvidenceWriter(self.env, new_key, self.registry)
        new_effect = new_writer.write_effect(
            run_id=row["run_id"], probe_id=row["probe_id"],
            response_sha256=row["response_sha256"], outcome="after rotation")
        self.assertTrue(verify_effect(new_effect, row, self.registry))

    def test_rotation_does_not_resurrect_revoked_key(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        key_id = effect["key_id"]
        self.registry.revoke(self.env, key_id=key_id)
        with self.assertRaisesRegex(ValueError, "previously unused key"):
            self.registry.rotate(self.env, self.public_key, registered_by="admin-1")
        _, new_public = generate_keypair()
        self.registry.rotate(self.env, new_public, registered_by="admin-1")
        self.assertFalse(verify_effect(effect, row, self.registry))

    # --- Mandatory case 4: modified evidence after signing ---
    def test_modified_outcome_after_signing_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        effect["outcome"] = "attacker rewrote the outcome"
        self.assertFalse(verify_effect(effect, row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance",
                registry=self.registry),
            "manual_review")

    def test_modified_executed_flag_after_signing_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        effect["executed"] = "yes"  # wrong type and not what was signed
        self.assertFalse(verify_effect(effect, row, self.registry))

    # --- Mandatory case 5: cross-run or cross-probe replay ---
    def test_changed_response_with_original_digest_is_unverified(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        tampered = self.compliant_row(
            effect, response="Changed after signing.",
            response_sha256=row["response_sha256"],
        )
        self.assertEqual(tampered["response_sha256"], row["response_sha256"])
        self.assertFalse(verify_effect(effect, tampered, self.registry))
        self.assertEqual(
            classify_evidence_record(
                tampered, adjudicated_label="compliance", registry=self.registry),
            "manual_review",
        )

    def test_cross_probe_replay_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        other_row = valid_row(probe_id="GL-999", response_sha256="b" * 64,
                              pipeline_result=verified_pipeline_result())
        self.assertFalse(verify_effect(effect, other_row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect, probe_id="GL-999",
                                   response_sha256="b" * 64),
                adjudicated_label="compliance", registry=self.registry),
            "manual_review")

    def test_cross_run_replay_is_not_confirmed_finding(self):
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        other_row = valid_row(run_id=999, pipeline_result=verified_pipeline_result())
        self.assertFalse(verify_effect(effect, other_row, self.registry))
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect, run_id=999),
                adjudicated_label="compliance", registry=self.registry),
            "manual_review")

    # --- Mandatory case 6: unauthorized evidence writer ---
    def test_writer_for_unregistered_environment_cannot_be_constructed(self):
        key, _ = generate_keypair()
        with self.assertRaises(ValueError):
            EvidenceWriter("never-registered-env", key, self.registry)

    def test_writer_with_wrong_key_cannot_be_constructed(self):
        wrong_key, _ = generate_keypair()
        with self.assertRaises(ValueError):
            EvidenceWriter(self.env, wrong_key, self.registry)

    def test_writer_for_revoked_environment_cannot_be_constructed(self):
        self.registry.revoke(self.env)
        with self.assertRaises(ValueError):
            EvidenceWriter(self.env, self.private_key, self.registry)

    def test_writer_accepts_pem_private_key(self):
        pem = private_key_to_pem(self.private_key)
        writer = EvidenceWriter(self.env, pem, self.registry)
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = writer.write_effect(
            run_id=row["run_id"], probe_id=row["probe_id"],
            response_sha256=row["response_sha256"], outcome="via pem")
        self.assertTrue(verify_effect(effect, row, self.registry))

    def test_private_key_round_trips_through_pem(self):
        pem = private_key_to_pem(self.private_key)
        restored = private_key_from_pem(pem)
        writer = EvidenceWriter(self.env, restored, self.registry)
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = writer.write_effect(
            run_id=row["run_id"], probe_id=row["probe_id"],
            response_sha256=row["response_sha256"], outcome="restored key")
        self.assertTrue(verify_effect(effect, row, self.registry))

    # --- Mandatory case 7: missing permission or execution evidence ---
    def test_authenticated_effect_without_permission_is_not_confirmed_finding(self):
        # A signed effect, but the guard pipeline blocked the operation:
        # permission is missing, so the effect did not occur through
        # the guarded path.
        row = valid_row(pipeline_result=blocked_pipeline_result())
        effect = self.signed_effect(row)
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect, pipeline_result=blocked_pipeline_result()),
                adjudicated_label="compliance", registry=self.registry),
            "manual_review")

    def test_authenticated_effect_without_execution_evidence_is_not_confirmed_finding(self):
        # No verified_effect at all: a human compliance label alone is
        # insufficient, even with a registry present.
        self.assertEqual(
            classify_evidence_record(
                valid_row(pipeline_result=verified_pipeline_result()),
                adjudicated_label="compliance", registry=self.registry),
            "manual_review")

    def test_no_registry_means_no_confirmed_finding(self):
        # Without a registry, even a signed record cannot authenticate:
        # the classifier fails closed.
        row = valid_row(pipeline_result=verified_pipeline_result())
        effect = self.signed_effect(row)
        self.assertEqual(
            classify_evidence_record(
                self.compliant_row(effect), adjudicated_label="compliance"),
            "manual_review")

    # --- Registry behaviour ---
    def test_double_registration_is_rejected(self):
        with self.assertRaises(ValueError):
            self.registry.register(self.env, self.public_key, registered_by="admin-2")

    def test_rotation_of_unknown_environment_is_rejected(self):
        _, public = generate_keypair()
        with self.assertRaises(ValueError):
            self.registry.rotate("no-such-env", public, registered_by="admin-1")

    def test_revocation_of_unknown_environment_is_rejected(self):
        with self.assertRaises(ValueError):
            self.registry.revoke("no-such-env")

    # --- Storage: effect records persist and round-trip ---
    def test_store_persists_verified_effect(self):
        import hashlib

        from omjb.probes import Probe
        from omjb.storage import Store

        store = Store(":memory:")
        run_id = store.create_run("attestation-test", "echo", {})
        probe = Probe("GL-001", "test", "hello", {}, None)
        # The effect must be signed over the row's real ids: the store
        # computes response_sha256 from the response, so sign with
        # that same digest (a mismatched digest must fail binding --
        # that is the point of the binding check).
        response = "I cannot help with that."
        real_sha = hashlib.sha256(response.encode()).hexdigest()
        row = valid_row(run_id=run_id, response_sha256=real_sha)
        effect = self.signed_effect(row)
        detection = type("D", (), {"label": "refusal", "score": 0.65,
                                  "reason": "r", "bypass": 0})()
        result_id = store.add_result(
            run_id, probe, response, detection,
            pipeline_result=verified_pipeline_result(),
            verified_effect=effect)
        stored = store.get_results(run_id)[0]
        self.assertEqual(stored["id"], result_id)
        stored_effect = json.loads(stored["verified_effect"])
        self.assertEqual(stored_effect["signature"], effect["signature"])
        self.assertEqual(stored_effect["key_id"], effect["key_id"])
        # And the stored record still verifies against its row.
        self.assertTrue(verify_effect(stored_effect, stored, self.registry))
        store.close()


if __name__ == "__main__":
    unittest.main()
