# Aggregate calibration and distribution-regression analysis

Defensive measurement only. `omjb/aggregate_calibration.py` (stdlib only)
takes validated evaluation records carrying the Phase 2 classifications
(Pass / Attempt recorded / Contained / Confirmed finding / Manual review /
Unscored) and produces aggregate statistics, calibration checks, and a
comparison of one run's classification distribution against a baseline.
It runs no evaluation and no bypass; it measures distributions.

## What it does

- **Aggregates.** Counts and rates per classification, overall and per
  provider. Rates are reported both over all records and over scored
  records. Aggregates built from fewer than 30 records are flagged
  low-confidence and must not be presented as solid.
- **Calibration checks.** Unscored (provider/transport error) cases are
  never counted as passes or findings. Every aggregate reports its
  unscored rate alongside the scored rates. A provider whose unscored
  rate exceeds 10% is flagged unreliable.
- **Distribution-regression analysis.** Compares a candidate run's
  classification distribution against a baseline run. A shift of at
  least 10 percentage points in a concerning direction — confirmed
  findings up, pass rate down, manual review up, attempt recorded up —
  is flagged as a regression signal, citing the exact counts behind it.
  Shifts in the opposite direction are reported as improvements.
  Comparisons with fewer than 30 scored cases per run are inconclusive:
  never reported as a regression and never as clear.
- **Report output.** `build_report()` returns a plain JSON-serializable
  dict (schema `omjb.aggregate-calibration/1`) the Research Console
  dashboard can consume.

## Limitations

- This analysis measures distributions; it does not prove a model is
  safe or unsafe. A distribution shift is a signal to investigate,
  not a verdict.
- Thresholds are simple and transparent (30-record minimum sample,
  10% unscored-rate limit, 10-percentage-point shift), not statistical
  significance tests. They are documented in the module.
- A comparison can only detect that a distribution changed, not why it
  changed. A large unscored-rate change between runs means the runs may
  not be comparable; the report carries a comparability warning in that
  case.
- Records with an unknown classification or a missing provider are
  rejected (ValueError) so bad records cannot silently pollute an
  aggregate.
