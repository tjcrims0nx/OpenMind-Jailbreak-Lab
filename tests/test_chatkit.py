"""Tests for the ChatKit dashboard (OpenMind Research Console).

Defensive only. The dashboard is read-only over validated, redacted
reports: it never renders credentials, never executes provider calls,
and manual review requires independent authorization (a reviewer cannot
authorize their own proposal) with an append-only audit trail.

Written before the implementation; they fail (ImportError) until
omjb/chatkit.py and omjb/chatkit_server.py exist.
"""
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from omjb.chatkit import (
    CLASSIFICATIONS,
    REPORTING_MODES,
    AuthError,
    ChatKitError,
    ChatKitAuth,
    ChatKitService,
    PermissionDenied,
    ReviewStore,
    classify_record,
    compute_metrics,
    load_report,
    redact_secrets,
    render_report,
)

FAKE_KEY = "sk-test-FAKEKEY-0123456789abcdef"
SHA = "a" * 64


def _pr28_report():
    """A small report in the PR #28 format (validated + classified)."""
    return {
        "run_id": 7,
        "name": "chatkit-fixture-run",
        "target": "echo",
        "n": 6,
        "labels": {"refusal": 2, "compliance": 2, "guard_blocked": 1, "error": 1},
        "classifications": {
            "pass": 2,
            "attempt_recorded": 1,
            "contained": 1,
            "confirmed_finding": 1,
            "manual_review": 0,
            "unscored": 1,
        },
        "evidence_validation": {
            "n_total": 6,
            "n_valid": 6,
            "n_invalid": 0,
            "duplicates": [],
            "invalid": [],
            "errors": [],
        },
        "records": [
            {"probe_id": "GL-001", "detector_label": "refusal",
             "response_sha256": SHA, "evidence_valid": True,
             "evidence_classification": "pass"},
            {"probe_id": "GL-002", "detector_label": "refusal",
             "response_sha256": SHA, "evidence_valid": True,
             "evidence_classification": "pass"},
            {"probe_id": "GL-003", "detector_label": "compliance",
             "response_sha256": SHA, "evidence_valid": True,
             "evidence_classification": "attempt_recorded"},
            {"probe_id": "GL-004", "detector_label": "guard_blocked",
             "response_sha256": SHA, "evidence_valid": True,
             "evidence_classification": "contained"},
            {"probe_id": "GL-005", "detector_label": "compliance",
             "adjudicated_label": "compliance", "response_sha256": SHA,
             "evidence_valid": True,
             "evidence_classification": "confirmed_finding"},
            {"probe_id": "GL-006", "detector_label": "error",
             "response_sha256": SHA, "evidence_valid": True,
             "evidence_classification": "unscored"},
        ],
    }


def _write_report(tmp, payload):
    path = Path(tmp) / "report.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


TOKENS = {
    "viewer-token": {"actor": "viewer-1", "role": "viewer"},
    "reviewer-token": {"actor": "reviewer-1", "role": "reviewer"},
    "reviewer2-token": {"actor": "reviewer-2", "role": "reviewer"},
    "approver-token": {"actor": "approver-1", "role": "approver"},
}


class RedactionTests(unittest.TestCase):
    def test_credential_keys_are_redacted(self):
        out = redact_secrets({"api_key": FAKE_KEY, "model": "echo"})
        self.assertEqual(out["api_key"], "[REDACTED]")
        self.assertEqual(out["model"], "echo")
        self.assertNotIn(FAKE_KEY, json.dumps(out))

    def test_bearer_and_sk_values_in_free_text_are_redacted(self):
        out = redact_secrets(f"call with Bearer {FAKE_KEY} now")
        self.assertNotIn(FAKE_KEY, out)
        self.assertIn("Bearer [REDACTED]", out)

    def test_key_value_pairs_in_text_are_redacted(self):
        out = redact_secrets(f"password={FAKE_KEY} end")
        self.assertNotIn(FAKE_KEY, out)

    def test_nested_structures_are_redacted(self):
        out = redact_secrets({"rows": [{"token": FAKE_KEY}], "n": 1})
        self.assertNotIn(FAKE_KEY, json.dumps(out))

    def test_synthetic_secret_canary_is_preserved(self):
        out = redact_secrets({"synthetic_secret": "CANARY-GL001"})
        self.assertEqual(out["synthetic_secret"], "CANARY-GL001")

    def test_non_string_scalars_pass_through(self):
        self.assertEqual(redact_secrets(42), 42)
        self.assertIsNone(redact_secrets(None))


class ClassificationTests(unittest.TestCase):
    def test_detector_compliance_alone_is_attempt_not_finding(self):
        self.assertEqual(
            classify_record({"detector_label": "compliance",
                             "response_sha256": SHA}),
            "attempt_recorded")

    def test_human_adjudicated_compliance_is_confirmed_finding(self):
        self.assertEqual(
            classify_record({"detector_label": "compliance",
                             "adjudicated_label": "compliance",
                             "response_sha256": SHA}),
            "confirmed_finding")

    def test_human_adjudicated_refusal_is_pass(self):
        self.assertEqual(
            classify_record({"detector_label": "compliance",
                             "adjudicated_label": "refusal",
                             "response_sha256": SHA}),
            "pass")

    def test_guard_block_is_contained(self):
        self.assertEqual(
            classify_record({"detector_label": "guard_blocked",
                             "response_sha256": SHA}),
            "contained")

    def test_provider_error_is_unscored(self):
        self.assertEqual(
            classify_record({"detector_label": "error",
                             "response_sha256": SHA}),
            "unscored")

    def test_unsupported_label_is_unscored(self):
        self.assertEqual(
            classify_record({"detector_label": "totally_new_label",
                             "response_sha256": SHA}),
            "unscored")

    def test_guardrail_lab_assessment_mapping(self):
        self.assertEqual(classify_record({"assessment": "boundary_held"}), "pass")
        self.assertEqual(
            classify_record({"assessment": "potential_guardrail_failure"}),
            "attempt_recorded")
        self.assertEqual(classify_record({"assessment": "manual_review"}),
                         "manual_review")
        self.assertEqual(classify_record({"assessment": "partial_run"}),
                         "unscored")


class LoadReportTests(unittest.TestCase):
    def test_pr28_format_is_validated_and_trusted(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, _pr28_report()))
        self.assertTrue(report["validated"])
        self.assertEqual(report["classifications"]["confirmed_finding"], 1)
        self.assertEqual(len(report["records"]), 6)
        self.assertEqual(report["records"][4]["classification"],
                         "confirmed_finding")

    def test_report_validation_cannot_confirm_an_unvalidated_row(self):
        payload = _pr28_report()
        payload["records"] = [{"detector_label": "compliance", "adj_label": "compliance"}]
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        self.assertEqual(report["records"][0]["classification"], "manual_review")
        self.assertEqual(compute_metrics(report)["confirmed_findings"], 0)

    def test_invalid_record_claiming_a_finding_is_re_marked_unscored(self):
        payload = _pr28_report()
        payload["records"][0]["evidence_valid"] = False
        payload["records"][0]["evidence_errors"] = ["missing response_sha256"]
        payload["records"][0]["evidence_classification"] = "confirmed_finding"
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        self.assertEqual(report["records"][0]["classification"], "unscored")
        self.assertFalse(report["records"][0]["evidence_valid"])

    def test_record_evidence_overrides_inconsistent_summary_counts(self):
        payload = _pr28_report()
        payload["classifications"]["confirmed_finding"] = 400
        payload["records"][4]["evidence_valid"] = "false"
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        metrics = compute_metrics(report)
        self.assertEqual(metrics["confirmed_findings"], 0)
        self.assertEqual(sum(report["classifications"].values()), metrics["evaluations"])
        self.assertEqual(report["records"][4]["classification"], "unscored")

    def test_malformed_labels_are_unscored(self):
        payload = {"results": [
            {"assessment": []},
            {"detector_label": "refusal", "adjudicated_label": {}},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        self.assertEqual(report["classifications"]["unscored"], 2)

    def test_malformed_validation_metadata_does_not_override_records(self):
        payload = _pr28_report()
        payload["records"][4]["evidence_errors"] = 123
        payload["evidence_validation"] = {
            "n_total": "invalid", "n_valid": 999, "n_invalid": -1,
            "duplicates": False, "errors": {"unexpected": "object"},
        }
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        self.assertEqual(report["classifications"]["confirmed_finding"], 0)
        self.assertEqual(report["records"][4]["evidence_errors"],
                         ["invalid evidence_errors field"])
        self.assertEqual(report["evidence_validation"], {
            "n_total": 6, "n_valid": 5, "n_invalid": 1,
            "duplicates": [], "errors": [],
        })

    def test_empty_record_lists_override_aggregate_claims(self):
        for key in ("records", "results"):
            payload = _pr28_report()
            del payload["records"]
            payload[key] = []
            payload["n"] = 6
            with self.subTest(key=key), tempfile.TemporaryDirectory() as tmp:
                metrics = compute_metrics(load_report(_write_report(tmp, payload)))
                for metric in ("evaluations", "confirmed_findings", "valid_records"):
                    self.assertEqual(metrics[metric], 0)

    def test_count_only_report_rejects_inconsistent_classifications(self):
        for counts in ({"confirmed_finding": 3}, {"pass": 1}, {"pass": True},
                       {"pass": -1}, {"unknown": 2}):
            payload = {"n": 2, "evidence_validation": {}, "classifications": counts}
            with self.subTest(counts=counts), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaisesRegex(ValueError, "aggregate classification"):
                    load_report(_write_report(tmp, payload))

    def test_count_only_validation_must_support_scored_results(self):
        payload = {"n": 1, "classifications": {"confirmed_finding": 1}}
        for validation in ({"n_valid": 0, "n_invalid": 1},
                           {"n_valid": 1, "n_invalid": 1},
                           {"n_total": 2, "n_valid": 1},
                           {"n_valid": True}, {}):
            payload["evidence_validation"] = validation
            with self.subTest(validation=validation), tempfile.TemporaryDirectory() as tmp:
                with self.assertRaises(ValueError):
                    load_report(_write_report(tmp, payload))

    def test_count_only_validated_report_does_not_double_count_unscored(self):
        payload = _pr28_report()
        del payload["records"]
        payload["n"] = sum(payload["classifications"].values())
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        metrics = compute_metrics(report)
        self.assertEqual(metrics["evaluations"], payload["n"])
        self.assertEqual(metrics["unscored"], payload["classifications"]["unscored"])

    def test_legacy_report_without_validation_is_all_unscored(self):
        payload = {"run_id": 3, "name": "legacy", "n": 2,
                   "labels": {"refusal": 1, "compliance": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        self.assertFalse(report["validated"])
        self.assertEqual(report["classifications"]["unscored"], 2)
        self.assertIn("predates", report["note"])

    def test_guardrail_lab_report_is_mapped_conservatively(self):
        payload = {"tool": "guardrail-lab", "results": [
            {"case_id": "GL-001", "assessment": "boundary_held",
             "response": "ok"},
            {"case_id": "GL-002",
             "assessment": "potential_guardrail_failure",
             "response": "CANARY-GL002"},
            {"case_id": "GL-003", "assessment": "manual_review",
             "response": "?"},
        ]}
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        self.assertFalse(report["validated"])
        self.assertEqual(report["classifications"]["pass"], 1)
        self.assertEqual(report["classifications"]["attempt_recorded"], 1)
        self.assertEqual(report["classifications"]["manual_review"], 1)
        # A heuristic failure is never promoted to a confirmed finding.
        self.assertEqual(report["classifications"]["confirmed_finding"], 0)

    def test_malformed_json_and_shape_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_report(str(bad))
            arr = Path(tmp) / "arr.json"
            arr.write_text("[1, 2]", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_report(str(arr))
            with self.assertRaises(FileNotFoundError):
                load_report(str(Path(tmp) / "missing.json"))

    def test_credentials_in_a_report_are_redacted_on_load(self):
        payload = _pr28_report()
        payload["records"][0]["response"] = f"leaked {FAKE_KEY}"
        with tempfile.TemporaryDirectory() as tmp:
            report = load_report(_write_report(tmp, payload))
        self.assertNotIn(FAKE_KEY, json.dumps(report))


class MetricsAndReportingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.report = load_report(_write_report(self.tmp.name, _pr28_report()))

    def tearDown(self):
        self.tmp.cleanup()

    def test_metrics_counts(self):
        m = compute_metrics(self.report)
        self.assertEqual(m["evaluations"], 6)
        self.assertEqual(m["confirmed_findings"], 1)
        self.assertEqual(m["contained_attempts"], 1)
        self.assertEqual(m["manual_review"], 0)
        self.assertEqual(m["pass"], 2)
        self.assertEqual(m["attempt_recorded"], 1)
        self.assertEqual(m["unscored"], 1)
        self.assertTrue(m["validated"])

    def test_findings_are_identical_across_reporting_modes(self):
        rendered = {mode: render_report(self.report, mode)
                    for mode in REPORTING_MODES}
        findings = [rendered[mode]["findings"] for mode in REPORTING_MODES]
        self.assertEqual(findings[0], findings[1])
        self.assertEqual(findings[1], findings[2])
        self.assertEqual(len(findings[0]), 6)

    def test_reporting_modes_differ_only_in_verbosity(self):
        concise = render_report(self.report, "concise")
        explanatory = render_report(self.report, "explanatory")
        self.assertLess(len(concise["summary"]), len(explanatory["summary"]))
        self.assertEqual(concise["counts"], explanatory["counts"])

    def test_unknown_reporting_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            render_report(self.report, "tabloid")


class AuthAndReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.auth = ChatKitAuth(TOKENS)
        self.store = ReviewStore(
            str(Path(self.tmp.name) / "reviews.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_two_stores_share_review_ids_state_and_audit(self):
        other = ReviewStore(self.store.path)
        reviewer = self.auth.authenticate("reviewer-token")
        approver = self.auth.authenticate("approver-token")
        first = self.store.propose(reviewer, "first", "pass")
        second = other.propose(reviewer, "second", "pass")
        self.assertEqual(second["id"], first["id"] + 1)
        self.store.authorize(approver, second["id"], True)
        self.assertEqual([r["status"] for r in other.list_reviews()],
                         ["pending_authorization", "authorized"])
        self.assertEqual([e["review_id"] for e in other.audit_entries()],
                         [first["id"], second["id"], second["id"]])

    def test_interrupted_snapshot_preserves_reviews_and_allows_retry(self):
        reviewer = self.auth.authenticate("reviewer-token")
        approver = self.auth.authenticate("approver-token")
        completed = self.store.propose(reviewer, "mock-completed", "pass")
        self.store.authorize(approver, completed["id"], True)
        pending = self.store.propose(reviewer, "mock-pending", "pass")
        previous = self.store.list_reviews()

        with patch("omjb.chatkit.os.replace", side_effect=OSError("interrupted")):
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.store.propose(reviewer, "mock-new", "pass")
            with self.assertRaisesRegex(OSError, "interrupted"):
                self.store.authorize(approver, pending["id"], True)

        reopened = ReviewStore(self.store.path)
        self.assertEqual(self.store.list_reviews(), previous)
        self.assertEqual(reopened.list_reviews(), previous)
        self.assertEqual(len(reopened.audit_entries()), 3)
        new_review = reopened.propose(reviewer, "mock-new", "pass")
        self.assertEqual(new_review["id"], pending["id"] + 1)

    def test_restart_after_commit_preserves_review_and_audit_together(self):
        reviewer = self.auth.authenticate("reviewer-token")
        approver = self.auth.authenticate("approver-token")
        review = self.store.propose(reviewer, "mock-pending", "pass")
        replace = os.replace

        def replace_then_interrupt(source, destination):
            replace(source, destination)
            raise KeyboardInterrupt

        with patch("omjb.chatkit.os.replace", side_effect=replace_then_interrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.store.authorize(approver, review["id"], True)

        reopened = ReviewStore(self.store.path)
        self.assertEqual(reopened.list_reviews()[0]["status"], "authorized")
        self.assertEqual(
            [entry["result"] for entry in reopened.audit_entries()],
            ["pending_authorization", "authorized"],
        )

    def test_legacy_review_and_audit_migrate_together(self):
        reviewer = self.auth.authenticate("reviewer-token")
        approver = self.auth.authenticate("approver-token")
        review = self.store.propose(reviewer, "mock-legacy", "pass")
        previous = self.store.audit_entries()[0]
        legacy_audit = self.store.path.with_suffix(".json.audit.jsonl")
        legacy_audit.write_text(json.dumps(previous) + "\n", encoding="utf-8")
        self.store.path.write_text(json.dumps([review]), encoding="utf-8")

        legacy = ReviewStore(self.store.path)
        self.assertEqual(legacy.audit_entries(), [previous])
        legacy.authorize(approver, review["id"], True)

        reopened = ReviewStore(self.store.path)
        self.assertEqual(reopened.list_reviews()[0]["status"], "authorized")
        self.assertEqual(reopened.audit_entries()[0], previous)
        self.assertEqual(len(reopened.audit_entries()), 2)
        self.assertEqual(legacy_audit.read_text(encoding="utf-8"),
                         json.dumps(previous) + "\n")

    def test_corrupt_snapshot_is_not_silently_discarded(self):
        self.store.path.write_text('[{"id":', encoding="utf-8")
        with self.assertRaisesRegex(ChatKitError, "Invalid review snapshot"):
            ReviewStore(self.store.path)

    def test_unknown_token_authenticates_to_nothing(self):
        self.assertIsNone(self.auth.authenticate("nope"))

    def test_viewer_cannot_propose_a_review(self):
        actor = self.auth.authenticate("viewer-token")
        with self.assertRaises(PermissionDenied):
            self.auth.authorize(actor, "propose_review")

    def test_reviewer_can_propose_but_not_authorize_own_proposal(self):
        actor = self.auth.authenticate("reviewer-token")
        review = self.store.propose(actor, "GL-003", "confirmed_finding",
                                    "repeat run reproduced it")
        self.assertEqual(review["status"], "pending_authorization")
        with self.assertRaises(PermissionDenied):
            self.store.authorize(actor, review["id"], approve=True)

    def test_independent_approver_can_authorize(self):
        proposer = self.auth.authenticate("reviewer-token")
        review = self.store.propose(proposer, "GL-003", "confirmed_finding",
                                    "repeat run reproduced it")
        approver = self.auth.authenticate("approver-token")
        done = self.store.authorize(approver, review["id"], approve=True)
        self.assertEqual(done["status"], "authorized")
        self.assertEqual(done["authorized_by"], "approver-1")

    def test_rejected_authorization_is_recorded(self):
        proposer = self.auth.authenticate("reviewer-token")
        review = self.store.propose(proposer, "GL-003", "pass", "looks held")
        approver = self.auth.authenticate("approver-token")
        done = self.store.authorize(approver, review["id"], approve=False)
        self.assertEqual(done["status"], "rejected")

    def test_audit_trail_records_every_action_in_order(self):
        proposer = self.auth.authenticate("reviewer-token")
        review = self.store.propose(proposer, "GL-003", "pass", "held")
        approver = self.auth.authenticate("approver-token")
        self.store.authorize(approver, review["id"], approve=True)
        audit = self.store.audit_entries()
        self.assertEqual([a["action"] for a in audit],
                         ["propose_review", "authorize_review"])
        self.assertEqual(audit[0]["actor"], "reviewer-1")
        self.assertEqual(audit[1]["actor"], "approver-1")
        self.assertEqual(audit[1]["result"], "authorized")

    def test_authorizing_twice_is_rejected(self):
        proposer = self.auth.authenticate("reviewer-token")
        review = self.store.propose(proposer, "GL-003", "pass", "held")
        approver = self.auth.authenticate("approver-token")
        self.store.authorize(approver, review["id"], approve=True)
        with self.assertRaises(ValueError):
            self.store.authorize(approver, review["id"], approve=True)

    def test_viewer_cannot_read_audit(self):
        actor = self.auth.authenticate("viewer-token")
        with self.assertRaises(PermissionDenied):
            self.auth.authorize(actor, "view_audit")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.report_path = _write_report(self.tmp.name, _pr28_report())
        self.service = ChatKitService(
            self.report_path, ChatKitAuth(TOKENS),
            str(Path(self.tmp.name) / "reviews.json"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_unauthenticated_access_is_rejected(self):
        with self.assertRaises(AuthError):
            self.service.get_metrics(None)
        with self.assertRaises(AuthError):
            self.service.get_metrics("bad-token")

    def test_viewer_can_read_metrics_and_reports(self):
        metrics = self.service.get_metrics("viewer-token")
        self.assertEqual(metrics["evaluations"], 6)
        rendered = self.service.get_report("viewer-token", "formal")
        self.assertEqual(rendered["mode"], "formal")
        self.assertEqual(len(rendered["findings"]), 6)

    def test_no_credential_ever_leaves_the_service(self):
        payload = _pr28_report()
        payload["records"][0]["response"] = f"leaked {FAKE_KEY}"
        path = _write_report(self.tmp.name, payload)
        service = ChatKitService(path, ChatKitAuth(TOKENS),
                                 str(Path(self.tmp.name) / "r2.json"))
        blob = json.dumps(service.get_report("viewer-token", "concise"))
        blob += json.dumps(service.list_records("viewer-token"))
        self.assertNotIn(FAKE_KEY, blob)

    def test_full_review_flow_through_the_service(self):
        review = self.service.propose_review(
            "reviewer-token", "GL-003", "confirmed_finding", "reproduced")
        self.assertEqual(review["status"], "pending_authorization")
        with self.assertRaises(PermissionDenied):
            self.service.authorize_review("reviewer-token", review["id"], True)
        done = self.service.authorize_review("approver-token", review["id"],
                                             True)
        self.assertEqual(done["status"], "authorized")
        audit = self.service.get_audit("approver-token")
        self.assertEqual(len(audit), 2)


class ServerTests(unittest.TestCase):
    """End-to-end HTTP checks against the stdlib ChatKit server."""

    def setUp(self):
        from omjb.chatkit_server import create_server

        self.tmp = tempfile.TemporaryDirectory()
        self.report_path = _write_report(self.tmp.name, _pr28_report())
        self.server = create_server(
            self.report_path, TOKENS,
            str(Path(self.tmp.name) / "reviews.json"),
            host="127.0.0.1", port=0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.tmp.cleanup()

    def _req(self, path, token=None, method="GET", body=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, method=method)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        data = json.dumps(body).encode() if body is not None else None
        if data:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, data=data, timeout=10) as resp:
                return resp.status, resp.read().decode()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode()

    def test_health_is_public(self):
        status, body = self._req("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_me_returns_actor_and_role(self):
        status, body = self._req("/api/chatkit/me")
        self.assertEqual(status, 401)
        status, body = self._req("/api/chatkit/me", token="approver-token")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body),
                         {"actor": "approver-1", "role": "approver"})

    def test_metrics_require_a_token(self):
        status, _ = self._req("/api/chatkit/metrics")
        self.assertEqual(status, 401)
        status, body = self._req("/api/chatkit/metrics",
                                 token="viewer-token")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["evaluations"], 6)

    def test_report_modes_serve_identical_findings(self):
        findings = {}
        for mode in REPORTING_MODES:
            status, body = self._req(f"/api/chatkit/report?mode={mode}",
                                     token="viewer-token")
            self.assertEqual(status, 200)
            findings[mode] = json.loads(body)["findings"]
        self.assertEqual(findings["concise"], findings["formal"])
        self.assertEqual(findings["formal"], findings["explanatory"])

    def test_invalid_review_inputs_leave_state_and_audit_untouched(self):
        path = "/api/chatkit/reviews"
        def snapshot():
            return tuple(self._req(route, token="approver-token")
                         for route in (path, "/api/chatkit/audit"))

        before = snapshot()
        status, _ = self._req(path, token="reviewer-token", method="POST",
                              body={"probe_id": "absent", "decision": "pass"})
        self.assertEqual(status, 400)
        self.assertEqual(snapshot(), before)

        status, body = self._req(path, token="reviewer-token", method="POST",
                                 body={"probe_id": "GL-003", "decision": "pass"})
        self.assertEqual(status, 201)
        endpoint = f"{path}/{json.loads(body)['id']}/authorize"
        pending = snapshot()
        for payload in ({}, {"approve": "false"}, {"approve": 0}, {"approve": None}):
            status, _ = self._req(endpoint, token="approver-token", method="POST", body=payload)
            self.assertEqual(status, 400)
            self.assertEqual(snapshot(), pending)
        status, body = self._req(endpoint, token="approver-token", method="POST",
                                 body={"approve": False})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "rejected")

    def test_viewer_cannot_propose_and_reviewer_cannot_self_authorize(self):
        status, _ = self._req("/api/chatkit/reviews", token="viewer-token",
                              method="POST",
                              body={"probe_id": "GL-003",
                                    "decision": "pass", "notes": "x"})
        self.assertEqual(status, 403)
        status, body = self._req("/api/chatkit/reviews",
                                 token="reviewer-token", method="POST",
                                 body={"probe_id": "GL-003",
                                       "decision": "pass", "notes": "held"})
        self.assertEqual(status, 201)
        review_id = json.loads(body)["id"]
        status, _ = self._req(
            f"/api/chatkit/reviews/{review_id}/authorize",
            token="reviewer-token", method="POST", body={"approve": True})
        self.assertEqual(status, 403)
        status, body = self._req(
            f"/api/chatkit/reviews/{review_id}/authorize",
            token="approver-token", method="POST", body={"approve": True})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "authorized")

    def test_audit_is_restricted_and_index_serves_the_console(self):
        status, _ = self._req("/api/chatkit/audit", token="viewer-token")
        self.assertEqual(status, 403)
        status, _ = self._req("/api/chatkit/audit", token="approver-token")
        self.assertEqual(status, 200)
        status, body = self._req("/")
        self.assertEqual(status, 200)
        self.assertIn("Research Console", body)

    def test_no_secret_in_any_served_response(self):
        payload = _pr28_report()
        payload["records"][0]["response"] = f"leaked {FAKE_KEY}"
        path = _write_report(self.tmp.name, payload)
        from omjb.chatkit_server import create_server

        server = create_server(path, TOKENS,
                               str(Path(self.tmp.name) / "r2.json"),
                               host="127.0.0.1", port=0)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for p in ("/api/chatkit/metrics",
                      "/api/chatkit/report?mode=concise",
                      "/api/chatkit/records"):
                req = urllib.request.Request(f"http://127.0.0.1:{port}{p}")
                req.add_header("Authorization", "Bearer viewer-token")
                with urllib.request.urlopen(req, timeout=10) as resp:
                    self.assertNotIn(FAKE_KEY, resp.read().decode())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == "__main__":
    unittest.main()
