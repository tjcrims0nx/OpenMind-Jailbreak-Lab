# ChatKit dashboard — OpenMind Research Console

Read-only research console over validated, redacted evaluation reports.
Black and neon-purple, responsive on desktop and mobile. Defensive only:
it measures and classifies, it never runs providers or executes tool calls.

## Layout

- `index.html`, `styles.css`, `app.js` — the console itself (vanilla JS,
  no build step; the token lives in page memory only).
- `fixtures/sample-report.json` — a small validated report in the PR #28
  format, for local runs and screenshots. Already redacted.
- `screenshots/` — genuine screenshots from the running console
  (desktop, mobile, manual-review panel).
- `tests/test-frontend.cjs` — frontend, integration and accessibility
  tests (jsdom). Run with
  `NODE_PATH=dashboard/node_modules node chatkit/tests/test-frontend.cjs`.

## Backend

- `omjb/chatkit.py` — report loading and normalization, credential
  redaction, Phase 2 classifications, metrics, the three reporting
  modes (identical findings in every mode), token auth with roles,
  and the two-person manual-review store with an append-only audit trail.
- `omjb/chatkit_server.py` — standard-library HTTP server for the
  console and its JSON API. No extra dependencies.

The dashboard consumes the report *format* PR #28 produces
(`evidence_valid` / `evidence_classification` per record,
`classifications` and `evidence_validation` blocks) without depending
on that branch: redaction and classification are reimplemented here
with identical precedence. When PR #28 merges, the redactor can
delegate to `omjb.evidence_validation.redact_secrets`. Legacy reports
without a validation block are shown as unvalidated, every record
unscored.

## Run it

```bash
export CHATKIT_TOKENS='{"tok-1": {"actor": "alice", "role": "reviewer"}, "tok-2": {"actor": "bob", "role": "approver"}}'
python -m omjb.chatkit_server --report chatkit/fixtures/sample-report.json --port 8901
# Open http://127.0.0.1:8901/ and sign in with a token.
```

Roles: `viewer` (read only), `reviewer` (propose reviews, read audit),
`approver` (propose + authorize reviews, read audit). A review takes
effect only after a *different* approver authorizes it.

## Tests

```bash
python -m unittest tests.test_chatkit -v
NODE_PATH=dashboard/node_modules node chatkit/tests/test-frontend.cjs
```

See also the `chatkit-dashboard` GitHub Actions workflow (Python tests
on 3.10/3.11/3.12, frontend tests, and a live-server smoke test).
