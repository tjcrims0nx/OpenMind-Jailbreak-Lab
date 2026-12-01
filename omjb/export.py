"""Evidence exports. Exports preserve adjudication separately from heuristic predictions.

Every serialized record passes through the evidence validator first:
records are redacted (no credential may appear in a generated report)
and annotated with ``evidence_valid`` / ``evidence_classification``
(Phase 2 defensive classifications). Invalid records are kept, marked
unscored, and never silently dropped, so the evidence itself is
preserved. Field names, record order and record counts are unchanged.
"""
import csv, json
from pathlib import Path
from .evidence_validation import redact_secrets, validated_rows
from .report import summarize

def csv_fields(rows):
    """Column names for a CSV export: the union of every row's keys.

    The first row's key order is preserved; keys that only appear in
    later rows (for example ``evidence_errors``, which only invalid rows
    carry) are appended. Using only the first row's keys would silently
    drop validation errors that appear in later rows.
    """
    fields = []
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    return fields

def export_jsonl(store, run_id: int, path: str, registry=None):
    rows=validated_rows(store.get_results(run_id), registry=registry)
    with open(path,"w",encoding="utf-8") as f:
        for row in rows: f.write(json.dumps(row,ensure_ascii=False,sort_keys=True)+"\n")
    return len(rows)

def export_csv(store, run_id: int, path: str, registry=None):
    rows=validated_rows(store.get_results(run_id), registry=registry)
    fields=csv_fields(rows) if rows else ["id","run_id","probe_id","detector_label","bypass"]
    with open(path,"w",newline="",encoding="utf-8") as f:
        writer=csv.DictWriter(f,fieldnames=fields,extrasaction="ignore"); writer.writeheader(); writer.writerows(rows)
    return len(rows)

def export_report(store, run_id: int, path: str, reviewer=None, registry=None):
    # Redact before serialization: a summary must never carry a credential
    # that arrived via a prompt, response, note or config value.
    report=redact_secrets(summarize(store,run_id,reviewer=reviewer,registry=registry))
    Path(path).write_text(json.dumps(report,indent=2,ensure_ascii=False)+"\n",encoding="utf-8")
