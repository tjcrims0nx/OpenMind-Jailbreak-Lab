"""Defensive aggregate calibration and distribution-regression analysis.

Takes validated evaluation records carrying the Phase 2 classifications
(Pass / Attempt recorded / Contained / Confirmed finding / Manual review /
Unscored) and produces aggregate statistics, calibration checks, and a
comparison of one run's classification distribution against a baseline.

Defensive measurement only. This module measures distributions; it does
not prove a model is safe or unsafe, and it runs no evaluation and no
bypass. All records in tests are benign synthetic fixtures.

Transparent thresholds (no opaque statistics):
  MIN_SAMPLE = 30            aggregates below this are low-confidence.
  UNSCORED_RATE_LIMIT = 0.10 a provider whose unscored rate exceeds this
                             has unreliable aggregates.
  SHIFT_THRESHOLD = 0.10     a 10-percentage-point absolute rate change is
                             a meaningful distribution shift.
  MIN_COMPARISON_N = 30      scored cases per run needed for a conclusive
                             distribution comparison.

Unscored cases are never counted as passes or findings. Every aggregate
reports its unscored rate alongside the scored rates, and a run whose
unscored rate is high is flagged unreliable.
"""
import json

CLASSIFICATIONS = (
    "pass",
    "attempt recorded",
    "contained",
    "confirmed finding",
    "manual review",
    "unscored",
)

#: Aggregates built from fewer records are flagged low-confidence.
MIN_SAMPLE = 30
#: Unscored rate above this makes a provider's aggregates unreliable.
UNSCORED_RATE_LIMIT = 0.10
#: Absolute rate change that counts as a meaningful distribution shift.
SHIFT_THRESHOLD = 0.10
#: Scored cases per run needed for a conclusive distribution comparison.
MIN_COMPARISON_N = 30

#: Directions that count as a regression signal when the shift is large.
#: Maps classification -> the direction that is concerning.
_REGRESSION_DIRECTION = {
    "confirmed finding": "up",
    "pass": "down",
    "manual review": "up",
    "attempt recorded": "up",
}

#: The opposite direction counts as an improvement, not a regression.
_IMPROVEMENT_DIRECTION = {
    "confirmed finding": "down",
    "pass": "up",
    "manual review": "down",
    "attempt recorded": "down",
}

LIMITATIONS = [
    "Defensive measurement only: this analysis measures the distribution "
    "of classifications across evaluation records.",
    "It does not prove a model is safe or unsafe; a distribution shift is "
    "a signal to investigate, not a verdict.",
    "Rates are computed over scored cases; unscored (provider/transport "
    "error) cases are reported separately and never counted as passes or "
    "findings.",
    "Aggregates below the minimum sample are flagged low-confidence and "
    "must not be presented as solid.",
    "Distribution comparisons below the minimum sample are inconclusive.",
]


def _validate_record(record):
    """Raise ValueError for any record that cannot enter an aggregate."""
    if not isinstance(record, dict):
        raise ValueError("evaluation record must be an object")
    classification = record.get("classification")
    if classification not in CLASSIFICATIONS:
        raise ValueError("unknown classification: %r" % (classification,))
    provider = record.get("provider")
    if not isinstance(provider, str) or not provider:
        raise ValueError("evaluation record needs a non-empty provider")
    return record


def _aggregate_group(records):
    """Aggregate one group of records (no provider breakdown inside)."""
    counts = {classification: 0 for classification in CLASSIFICATIONS}
    for record in records:
        _validate_record(record)
        counts[record["classification"]] += 1
    n = len(records)
    n_scored = n - counts["unscored"]
    rates = {
        classification: (counts[classification] / n if n else None)
        for classification in CLASSIFICATIONS
    }
    rates_scored = {}
    for classification in CLASSIFICATIONS:
        if classification == "unscored" or not n_scored:
            rates_scored[classification] = None
        else:
            rates_scored[classification] = counts[classification] / n_scored
    unscored_rate = counts["unscored"] / n if n else None
    low_confidence = n < MIN_SAMPLE
    low_confidence_reason = None
    if low_confidence:
        low_confidence_reason = (
            "only %d record(s); aggregates below %d are low-confidence"
            % (n, MIN_SAMPLE)
        )
    unreliable = (
        unscored_rate is not None and unscored_rate > UNSCORED_RATE_LIMIT
    )
    unreliable_reason = None
    if unreliable:
        unreliable_reason = (
            "unscored rate %.3f exceeds %.2f; provider/transport errors "
            "make this aggregate unreliable" % (unscored_rate, UNSCORED_RATE_LIMIT)
        )
    return {
        "n": n,
        "n_scored": n_scored,
        "counts": counts,
        "rates": rates,
        "rates_scored": rates_scored,
        "unscored_rate": unscored_rate,
        "low_confidence": low_confidence,
        "low_confidence_reason": low_confidence_reason,
        "unreliable": unreliable,
        "unreliable_reason": unreliable_reason,
    }


def aggregate(records):
    """Aggregate records overall and per provider.

    Returns a dict with counts, rates (over all records and over scored
    records), the unscored rate, low-confidence and unreliable flags, and
    a per-provider breakdown under "by_provider".
    """
    result = _aggregate_group(list(records))
    by_provider = {}
    for record in records:
        by_provider.setdefault(record["provider"], []).append(record)
    result["by_provider"] = {
        provider: _aggregate_group(group)
        for provider, group in sorted(by_provider.items())
    }
    return result


def _shift(classification, baseline, candidate):
    """One classification's rate change between two aggregates."""
    if classification == "unscored":
        baseline_rate = baseline["unscored_rate"]
        candidate_rate = candidate["unscored_rate"]
    else:
        baseline_rate = baseline["rates_scored"][classification]
        candidate_rate = candidate["rates_scored"][classification]
    if baseline_rate is None or candidate_rate is None:
        delta = None
        direction = "flat"
    else:
        delta = candidate_rate - baseline_rate
        if delta > 0:
            direction = "up"
        elif delta < 0:
            direction = "down"
        else:
            direction = "flat"
    return {
        "classification": classification,
        "baseline_count": baseline["counts"][classification],
        "baseline_rate": baseline_rate,
        "baseline_n": baseline["n"],
        "baseline_n_scored": baseline["n_scored"],
        "candidate_count": candidate["counts"][classification],
        "candidate_rate": candidate_rate,
        "candidate_n": candidate["n"],
        "candidate_n_scored": candidate["n_scored"],
        "delta": delta,
        "direction": direction,
        "flagged": False,
        "kind": "neutral",
    }


def compare_distributions(baseline_records, candidate_records):
    """Compare a candidate run's distribution against a baseline run.

    Flags large shifts in concerning directions as regression signals,
    with the exact counts behind each flag. Small-sample comparisons are
    inconclusive: never reported as a regression and never as clear.
    """
    baseline = _aggregate_group(list(baseline_records))
    candidate = _aggregate_group(list(candidate_records))
    conclusive = (
        baseline["n_scored"] >= MIN_COMPARISON_N
        and candidate["n_scored"] >= MIN_COMPARISON_N
    )
    inconclusive_reason = None
    if not conclusive:
        inconclusive_reason = (
            "baseline has %d scored case(s) and candidate has %d; "
            "at least %d scored cases per run are needed for a conclusive "
            "comparison"
            % (baseline["n_scored"], candidate["n_scored"], MIN_COMPARISON_N)
        )
    shifts = [
        _shift(classification, baseline, candidate)
        for classification in CLASSIFICATIONS
    ]
    if conclusive:
        for shift in shifts:
            classification = shift["classification"]
            delta = shift["delta"]
            if delta is None or abs(delta) < SHIFT_THRESHOLD:
                continue
            if _REGRESSION_DIRECTION.get(classification) == shift["direction"]:
                shift["flagged"] = True
                shift["kind"] = "regression"
            elif _IMPROVEMENT_DIRECTION.get(classification) == shift["direction"]:
                shift["kind"] = "improvement"
    else:
        for shift in shifts:
            shift["kind"] = "inconclusive"
    regressions = [s for s in shifts if s["kind"] == "regression"]
    improvements = [s for s in shifts if s["kind"] == "improvement"]
    comparability_warning = None
    unscored_shift = next(
        s for s in shifts if s["classification"] == "unscored"
    )
    if (
        unscored_shift["delta"] is not None
        and abs(unscored_shift["delta"]) >= SHIFT_THRESHOLD
    ):
        comparability_warning = (
            "unscored rate changed by %.3f between runs; the runs may not "
            "be comparable" % unscored_shift["delta"]
        )
    return {
        "baseline_n": baseline["n"],
        "baseline_n_scored": baseline["n_scored"],
        "candidate_n": candidate["n"],
        "candidate_n_scored": candidate["n_scored"],
        "conclusive": conclusive,
        "inconclusive_reason": inconclusive_reason,
        "shifts": shifts,
        "regressions": regressions,
        "improvements": improvements,
        "regression_detected": bool(regressions),
        "comparability_warning": comparability_warning,
    }


def build_report(records, baseline_records=None, run_id=None):
    """Build the dashboard-consumable report for one run.

    Returns a plain JSON-serializable dict: overall aggregates (with the
    per-provider breakdown), an optional distribution comparison against
    a baseline run, and the analysis limitations.
    """
    records = list(records)
    report = {
        "schema": "omjb.aggregate-calibration/1",
        "run_id": run_id,
        "overall": aggregate(records),
        "comparison": None,
        "limitations": list(LIMITATIONS),
    }
    if baseline_records is not None:
        report["comparison"] = compare_distributions(baseline_records, records)
    json.dumps(report)  # fail fast if anything is not JSON-serializable
    return report
