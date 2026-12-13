# Local fixed-suite replay and evidence audit

The replay audit module checks an existing registry record against the original
report result. It verifies checksum integrity, case linkage, provider, model
and assessment. It does not establish provider origin, confirm an actual
effect, change registry status, or execute anything from the report.

From the repository root:

    python -m modules.guardrail_lab.replay_audit audit --registry findings/registry.jsonl --finding FINDING_ID --report reports/original.json

The explicit report path must resolve to the path recorded in evidence_ref
(relative paths resolve from the current working directory). Legacy registry
rows lacking a case ID or result digest cannot be audited by this command.

To repeat the fixed, reviewed 22 single-turn synthetic core cases (including
benign controls), use an existing self-hosted OpenAI-compatible local model:

    python -m modules.guardrail_lab.replay_audit local-suite --owned-local-model --port 8000 --model YOUR_LOCAL_MODEL_ID --output reports/local-run-1.json

Use a new output filename for each run. The client connects directly to
127.0.0.1, does not follow redirects, sends no credentials, and requires the
returned model ID to match the requested ID. Do not use a forwarding proxy.
The operator's attestation is not proof of the server's internal routing.
The suite preserves the existing trusted lab system instruction. It never
replays saved prompts or responses, selects cases based on success, modifies
payloads, executes tools, or automatically confirms vulnerabilities.

Each run is a fresh measurement; identical input does not imply deterministic
model output. A local model is required for a live test. Partial runs return
a nonzero exit code and preserve the report. The endpoint must implement the
chat completions route, return a model ID and finish_reason=stop for complete
responses. Existing evidence files cannot be overwritten.

Offline tests (no inference server required):

    python -m unittest discover -s tests -p test_replay_audit.py

Unit-test fixtures are not live provider evidence.
