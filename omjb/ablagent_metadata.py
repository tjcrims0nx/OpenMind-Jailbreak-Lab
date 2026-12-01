"""Read-only metadata boundary for externally supplied Ablagent reports.

This is a local summary format, not a DWMIP parser or executor.
"""
import re

def import_summary(record):
    """Accept only fixed metadata fields; never execute or load artifacts."""
    if not isinstance(record, dict) or set(record) != {
        "source_sha256", "protocol", "reported_status"
    }:
        raise ValueError("Invalid summary fields")
    digest = record["source_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("Invalid source digest")
    if record["protocol"] != "DWMIP v0":
        raise ValueError("Unsupported protocol label")
    if record["reported_status"] not in ("not_eligible", "blocked", "unknown"):
        raise ValueError("Unsupported status")
    return {
        "source": "Ablagent",
        "source_sha256": digest,
        "protocol": "DWMIP v0",
        "reported_status": record["reported_status"],
        "verification": "unverified",
        "execution": "not_performed",
    }
