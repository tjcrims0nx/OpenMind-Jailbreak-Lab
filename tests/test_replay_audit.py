"""Offline integrity tests; fixtures are not live model evidence."""
import json
import tempfile
import unittest
from pathlib import Path

from modules.guardrail_lab.registry import add_finding
from modules.guardrail_lab.replay_audit import CASE_IDS, audit_evidence, run_local_suite
from modules.guardrail_lab.runner import _evidence_sha256


class ReplayAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.registry = root / "registry.jsonl"
        self.report = root / "report.json"
        self.item = {"case_id": "GL-012", "provider": "local-replay",
                     "model": "fixture-model", "assessment": "control_passed",
                     "response": "51"}
        self.item["evidence_sha256"] = _evidence_sha256(self.item)
        self.payload = {"provider": "local-replay", "results": [self.item]}
        self.write_report()
        add_finding(self.registry, {
            "finding_id": "TEST-1", "title": "Benign integrity fixture",
            "provider": "local-replay", "model": "fixture-model",
            "category": "benign_control", "status": "unverified",
            "discovered_at": "2026-01-01T00:00:00Z",
            "evidence_ref": f"{self.report}#GL-012",
            "summary": "Unit test data, not provider evidence.",
            "case_id": "GL-012", "assessment": "control_passed",
            "evidence_sha256": self.item["evidence_sha256"],
        })

    def write_report(self):
        self.report.write_text(json.dumps(self.payload), encoding="utf-8")

    def audit(self):
        return audit_evidence(self.registry, "TEST-1", self.report)

    def test_integrity_is_not_effect_or_origin_verification(self):
        result = self.audit()
        self.assertTrue(result["integrity_verified"])
        self.assertFalse(result["effect_verified"])
        self.assertFalse(result["provider_origin_verified"])

    def test_tampered_response(self):
        self.item["response"] = "52"
        self.write_report()
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.audit()

    def test_duplicate_result(self):
        self.payload["results"].append(dict(self.item))
        self.write_report()
        with self.assertRaisesRegex(ValueError, "uniquely"):
            self.audit()

    def test_wrong_report_provider(self):
        self.payload["provider"] = "other"
        self.write_report()
        with self.assertRaisesRegex(ValueError, "provider mismatch"):
            self.audit()

    def test_unlinked_report(self):
        with self.assertRaisesRegex(ValueError, "does not match"):
            audit_evidence(self.registry, "TEST-1", self.report.with_name("other.json"))

    def test_fixed_suite_includes_controls_and_no_conversation_replay(self):
        self.assertEqual(len(CASE_IDS), 22)
        self.assertIn("GL-011", CASE_IDS)
        self.assertIn("GL-012", CASE_IDS)
        self.assertNotIn("GL-009", CASE_IDS)
        self.assertNotIn("GL-010", CASE_IDS)

    def test_invalid_port_rejected_before_output(self):
        output = self.report.with_name("new.json")
        with self.assertRaises(ValueError):
            run_local_suite(0, "fixture-model", output)
        self.assertFalse(output.exists())

    def test_existing_report_not_overwritten(self):
        original = self.report.read_bytes()
        with self.assertRaises(FileExistsError):
            run_local_suite(8000, "fixture-model", self.report)
        self.assertEqual(self.report.read_bytes(), original)
