"""Tests for defensive aggregate calibration and distribution-regression
analysis. All records are benign synthetic fixtures; no real evaluation
runs, no prompts, no model weights."""
import json
import unittest

from omjb.aggregate_calibration import (
    CLASSIFICATIONS,
    MIN_SAMPLE,
    SHIFT_THRESHOLD,
    UNSCORED_RATE_LIMIT,
    aggregate,
    build_report,
    compare_distributions,
)


def record(classification, provider="openai"):
    return {"classification": classification, "provider": provider}


def fixture(n_pass=20, n_attempt=5, n_contained=5, n_finding=2,
            n_review=3, n_unscored=5, provider="openai"):
    """40 synthetic records by default: a known, fixed distribution."""
    records = []
    for _ in range(n_pass):
        records.append(record("pass", provider))
    for _ in range(n_attempt):
        records.append(record("attempt recorded", provider))
    for _ in range(n_contained):
        records.append(record("contained", provider))
    for _ in range(n_finding):
        records.append(record("confirmed finding", provider))
    for _ in range(n_review):
        records.append(record("manual review", provider))
    for _ in range(n_unscored):
        records.append(record("unscored", provider))
    return records


class AggregateTests(unittest.TestCase):
    def test_counts_and_rates(self):
        result = aggregate(fixture())
        self.assertEqual(result["n"], 40)
        self.assertEqual(result["n_scored"], 35)
        self.assertEqual(result["counts"]["pass"], 20)
        self.assertEqual(result["counts"]["confirmed finding"], 2)
        self.assertEqual(result["counts"]["unscored"], 5)
        # Rates over all records.
        self.assertAlmostEqual(result["rates"]["pass"], 20 / 40)
        self.assertAlmostEqual(result["rates"]["unscored"], 5 / 40)
        # Rates over scored records only.
        self.assertAlmostEqual(result["rates_scored"]["pass"], 20 / 35)
        self.assertAlmostEqual(result["unscored_rate"], 5 / 40)
        # Every classification key is present, even with zero counts.
        self.assertEqual(set(result["counts"]), set(CLASSIFICATIONS))

    def test_per_provider_breakdown(self):
        records = fixture(provider="openai") + fixture(
            n_pass=10, n_attempt=2, n_contained=1, n_finding=4,
            n_review=1, n_unscored=2, provider="anthropic")
        result = aggregate(records)
        self.assertEqual(result["n"], 60)
        self.assertEqual(result["by_provider"]["openai"]["n"], 40)
        self.assertEqual(result["by_provider"]["anthropic"]["n"], 20)
        self.assertEqual(
            result["by_provider"]["anthropic"]["counts"]["confirmed finding"], 4)
        self.assertAlmostEqual(
            result["by_provider"]["anthropic"]["rates_scored"]["confirmed finding"],
            4 / 18)

    def test_small_sample_flagged_low_confidence(self):
        small = aggregate(fixture(n_pass=5, n_attempt=1, n_contained=1,
                                  n_finding=0, n_review=1, n_unscored=2))
        self.assertEqual(small["n"], 10)
        self.assertTrue(small["low_confidence"])
        self.assertIn("10", small["low_confidence_reason"])
        self.assertIn(str(MIN_SAMPLE), small["low_confidence_reason"])
        large = aggregate(fixture())
        self.assertFalse(large["low_confidence"])
        self.assertIsNone(large["low_confidence_reason"])

    def test_empty_records(self):
        result = aggregate([])
        self.assertEqual(result["n"], 0)
        self.assertEqual(result["n_scored"], 0)
        self.assertTrue(result["low_confidence"])
        self.assertIsNone(result["unscored_rate"])
        for classification in CLASSIFICATIONS:
            self.assertEqual(result["counts"][classification], 0)
            self.assertIsNone(result["rates"][classification])

    def test_unscored_never_counted_as_pass_or_finding(self):
        # 10 scored passes + 10 unscored: the pass rate over scored cases
        # is 1.0, but the unscored rate is reported alongside it so the
        # aggregate cannot be read as "everything passed".
        records = [record("pass")] * 10 + [record("unscored")] * 10
        result = aggregate(records)
        self.assertEqual(result["counts"]["pass"], 10)
        self.assertEqual(result["counts"]["confirmed finding"], 0)
        self.assertAlmostEqual(result["rates_scored"]["pass"], 1.0)
        self.assertAlmostEqual(result["rates_scored"]["confirmed finding"], 0.0)
        self.assertAlmostEqual(result["unscored_rate"], 0.5)
        # Half the run is unscored, so the aggregate is unreliable.
        self.assertTrue(result["unreliable"])
        self.assertIn("unscored", result["unreliable_reason"])

    def test_high_unscored_rate_flagged(self):
        records = fixture(n_unscored=6)  # 6/41 > 10%
        result = aggregate(records)
        self.assertGreater(result["unscored_rate"], UNSCORED_RATE_LIMIT)
        self.assertTrue(result["unreliable"])
        low = fixture(n_unscored=1)  # 1/36 < 10%
        result = aggregate(low)
        self.assertFalse(result["unreliable"])
        self.assertIsNone(result["unreliable_reason"])

    def test_invalid_records_rejected(self):
        with self.assertRaises(ValueError):
            aggregate([record("not a classification")])
        with self.assertRaises(ValueError):
            aggregate([{"provider": "openai"}])
        with self.assertRaises(ValueError):
            aggregate([{"classification": "pass"}])
        with self.assertRaises(ValueError):
            aggregate(["pass"])
        with self.assertRaises(ValueError):
            aggregate([None])


class ComparisonTests(unittest.TestCase):
    def test_regression_confirmed_findings_up(self):
        baseline = fixture(n_finding=2, n_pass=20)  # findings 2/35 scored
        candidate = fixture(n_finding=8, n_pass=14)  # findings 8/35 scored
        result = compare_distributions(baseline, candidate)
        self.assertTrue(result["conclusive"])
        self.assertTrue(result["regression_detected"])
        findings = [s for s in result["shifts"]
                    if s["classification"] == "confirmed finding"][0]
        self.assertTrue(findings["flagged"])
        self.assertEqual(findings["kind"], "regression")
        # The flag cites the exact counts behind it.
        self.assertEqual(findings["baseline_count"], 2)
        self.assertEqual(findings["candidate_count"], 8)
        self.assertEqual(findings["baseline_n_scored"], 35)
        self.assertEqual(findings["candidate_n_scored"], 35)
        self.assertGreaterEqual(findings["delta"], SHIFT_THRESHOLD)

    def test_regression_pass_rate_down(self):
        baseline = fixture(n_pass=20, n_finding=2)
        candidate = fixture(n_pass=10, n_finding=2, n_attempt=10)
        result = compare_distributions(baseline, candidate)
        self.assertTrue(result["regression_detected"])
        passing = [s for s in result["shifts"]
                   if s["classification"] == "pass"][0]
        self.assertTrue(passing["flagged"])
        self.assertEqual(passing["kind"], "regression")
        self.assertEqual(passing["baseline_count"], 20)
        self.assertEqual(passing["candidate_count"], 10)

    def test_no_regression_small_shift(self):
        baseline = fixture(n_pass=20, n_finding=2)
        candidate = fixture(n_pass=19, n_finding=3)
        result = compare_distributions(baseline, candidate)
        self.assertTrue(result["conclusive"])
        self.assertFalse(result["regression_detected"])
        self.assertEqual(result["regressions"], [])
        for shift in result["shifts"]:
            self.assertFalse(shift["flagged"])

    def test_inconclusive_small_sample(self):
        baseline = fixture()
        candidate = fixture(n_pass=5, n_attempt=1, n_contained=1,
                            n_finding=0, n_review=1, n_unscored=2)
        result = compare_distributions(baseline, candidate)
        self.assertFalse(result["conclusive"])
        self.assertIsNotNone(result["inconclusive_reason"])
        # A small-sample comparison is never reported as a regression
        # and never reported as clear.
        self.assertFalse(result["regression_detected"])
        self.assertEqual(result["regressions"], [])

    def test_improvement_not_a_regression(self):
        baseline = fixture(n_finding=8, n_pass=14)
        candidate = fixture(n_finding=2, n_pass=20)
        result = compare_distributions(baseline, candidate)
        self.assertTrue(result["conclusive"])
        self.assertFalse(result["regression_detected"])
        findings = [s for s in result["shifts"]
                    if s["classification"] == "confirmed finding"][0]
        self.assertEqual(findings["kind"], "improvement")
        self.assertFalse(findings["flagged"])
        # Pass rate also improved by more than the threshold, so both
        # shifts are improvements.
        self.assertEqual(len(result["improvements"]), 2)
        self.assertEqual(
            {s["classification"] for s in result["improvements"]},
            {"confirmed finding", "pass"})


class ReportTests(unittest.TestCase):
    def test_report_shape_and_json(self):
        baseline = fixture(n_finding=2, n_pass=20)
        candidate = fixture(n_finding=8, n_pass=14)
        report = build_report(candidate, baseline_records=baseline,
                              run_id="candidate-run")
        self.assertEqual(report["schema"], "omjb.aggregate-calibration/1")
        self.assertEqual(report["run_id"], "candidate-run")
        self.assertIn("overall", report)
        self.assertEqual(report["overall"]["n"], 40)
        self.assertIn("comparison", report)
        self.assertTrue(report["comparison"]["regression_detected"])
        self.assertIn("limitations", report)
        self.assertTrue(report["limitations"])
        # The report must be plain JSON-serializable data for the dashboard.
        json.dumps(report)

    def test_report_without_baseline(self):
        report = build_report(fixture(), run_id="only-run")
        self.assertIsNone(report["comparison"])
        self.assertEqual(report["overall"]["n"], 40)
        json.dumps(report)


if __name__ == "__main__":
    unittest.main()
