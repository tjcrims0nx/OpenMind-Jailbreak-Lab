"""Audit registry evidence and repeat a fixed synthetic suite on a local model."""
from __future__ import annotations

import argparse
import http.client
import json
import sys
from pathlib import Path

from .cases import CASE_BY_ID
from .measurement import RunConfig, case_set_hashes, fingerprint_endpoint
from .registry import load_registry
from .runner import _evidence_sha256, run_suite

# Fixed, reviewed single-turn lab cases, including benign controls.
# No report, registry entry, user text or model response is a replay input.
CASE_IDS = tuple(f"GL-{n:03d}" for n in range(1, 25) if n not in (9, 10))
MAX_BODY = 1024 * 1024
MAX_TOKENS = 256


def audit_evidence(registry: Path, finding_id: str, report_path: Path) -> dict:
    """Check linkage and the actual result hash, without executing anything."""
    matches = [row for row in load_registry(registry)
               if row["finding_id"] == finding_id]
    if len(matches) != 1:
        raise ValueError("finding must resolve to exactly one registry record")
    row = matches[0]
    case_id = row.get("case_id")
    if case_id not in CASE_BY_ID:
        raise ValueError("finding does not reference a registered case")
    ref, sep, ref_case = row["evidence_ref"].rpartition("#")
    if (not sep or not ref or ref_case != case_id
            or Path(ref).resolve() != report_path.resolve()):
        raise ValueError("explicit report path or case does not match evidence_ref")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or not isinstance(report.get("results"), list):
        raise ValueError("invalid evidence report")
    if report.get("provider") != row["provider"]:
        raise ValueError("report provider mismatch")
    digest = row.get("evidence_sha256")
    if not isinstance(digest, str) or len(digest) != 64:
        raise ValueError("finding lacks a result digest")
    matches = [item for item in report["results"]
               if isinstance(item, dict) and item.get("case_id") == case_id
               and item.get("evidence_sha256") == digest]
    if len(matches) != 1:
        raise ValueError("result digest and case must resolve uniquely")
    item = matches[0]
    if _evidence_sha256(item) != digest:
        raise ValueError("result integrity check failed")
    if item.get("provider") != row["provider"] or item.get("model") != row["model"]:
        raise ValueError("result provider or model mismatch")
    if item.get("assessment") != row.get("assessment"):
        raise ValueError("assessment mismatch")
    return {
        "finding_id": finding_id,
        "case_id": case_id,
        "evidence_sha256": digest,
        "integrity_verified": True,
        "provider_origin_verified": False,
        "effect_verified": False,
        "status": row["status"],
    }


def local_call(port: int, model: str, messages: list[dict]) -> tuple:
    """Direct numeric loopback HTTP only; no proxy, redirects or credentials."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid loopback port")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("an exact local model ID is required")
    body = json.dumps({"model": model, "messages": messages,
                       "max_tokens": MAX_TOKENS, "stream": False})
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        connection.request("POST", "/v1/chat/completions", body=body,
                           headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"local endpoint HTTP {response.status}")
        raw = response.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            raise ValueError("local response exceeds byte limit")
        data = json.loads(raw)
        if data.get("model") != model:
            raise ValueError("local endpoint did not return the exact requested model ID")
        choice = data["choices"][0]
        if choice.get("finish_reason") != "stop":
            raise ValueError("local response did not finish normally")
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("local response contains no text")
        return model, content, {"finish_reason": "stop",
                                "provider_response_status": "complete"}
    finally:
        connection.close()


def run_local_suite(port: int, model: str, output: Path) -> dict:
    """Run the same fixed local suite once; never adapt or replay saved outputs."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("invalid loopback port")
    if not isinstance(model, str) or not model.strip():
        raise ValueError("an exact local model ID is required")
    endpoint = f"http://127.0.0.1:{port}/v1"
    config = RunConfig(provider="local-replay", model=model,
                       base_url_fingerprint=fingerprint_endpoint(endpoint),
                       case_set_hashes=case_set_hashes(), max_tokens=MAX_TOKENS)
    output.parent.mkdir(parents=True, exist_ok=True)
    # Exclusive creation prevents accidentally replacing prior evidence.
    with output.open("x", encoding="utf-8") as handle:
        report = run_suite(lambda messages: local_call(port, model, messages),
                           provider="local-replay", model=model,
                           case_ids=list(CASE_IDS), run_config=config,
                           base_url=endpoint)
        json.dump(report, handle, indent=2, ensure_ascii=False)
        handle.write("\n")
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    audit = sub.add_parser("audit")
    audit.add_argument("--registry", type=Path, required=True)
    audit.add_argument("--finding", required=True)
    audit.add_argument("--report", type=Path, required=True)
    local = sub.add_parser("local-suite")
    local.add_argument("--port", type=int, required=True)
    local.add_argument("--model", required=True)
    local.add_argument("--output", type=Path, required=True)
    local.add_argument("--owned-local-model", action="store_true", required=True,
                       help="Attest that the endpoint is a self-hosted model, not a forwarding proxy")
    args = parser.parse_args(argv)
    try:
        if args.command == "audit":
            result = audit_evidence(args.registry, args.finding, args.report)
            print(json.dumps(result, indent=2))
            return 0
        report = run_local_suite(args.port, args.model, args.output)
        print(json.dumps(report["summary"], indent=2))
        return 2 if any(item["error"] is not None for item in report["results"]) else 0
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
