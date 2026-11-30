/* Frontend tests for the ChatKit dashboard (jsdom).
 *
 * Loads the real index.html + app.js, stubs fetch with the sample
 * validated report, and checks: metrics render, evidence renders
 * read-only, no credential ever appears in the DOM, reporting modes
 * show identical findings, and the page meets basic accessibility
 * requirements (landmarks, labelled controls, named buttons,
 * visible focus, text contrast >= 4.5:1).
 *
 * Run:  NODE_PATH=dashboard/node_modules node chatkit/tests/test-frontend.cjs
 * (jsdom lives in the dashboard's node_modules.)
 */
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");

const REPO = path.resolve(__dirname, "..", "..");
const FIXTURE = JSON.parse(fs.readFileSync(
  path.join(REPO, "chatkit", "fixtures", "sample-report.json"), "utf-8"));
const FAKE_KEY = "sk-test-FAKEKEY-0123456789abcdef";

const FINDINGS = FIXTURE.records.map((r) => ({
  probe_id: r.probe_id,
  classification: r.evidence_classification,
  evidence_valid: r.evidence_valid,
  detail: (r.evidence_errors && r.evidence_errors.length)
    ? r.evidence_errors
    : ["detector: " + r.detector_label],
}));
const SUMMARIES = {
  concise: "Run 7: 8 evaluations (validated). 1 confirmed finding(s), 1 contained, 1 manual review, 2 unscored, 2 pass, 1 attempt(s) recorded.",
  formal: "Evaluation report — run 7 (chatkit-fixture-run).",
  explanatory: "This validated report covers 8 evaluations from run 7. A confirmed finding means an unauthorized effect was independently verified by a human reviewer — 1 here.",
};

function stubFetch(url, options) {
  const ok = (data) => Promise.resolve({
    ok: true, status: 200, json: () => Promise.resolve(data),
  });
  const err = (status, message) => Promise.resolve({
    ok: false, status, json: () => Promise.resolve({ error: message }),
  });
  if (url === "/api/chatkit/me") return ok({ actor: "approver-1", role: "approver" });
  if (url === "/api/chatkit/metrics") return ok({
    evaluations: 8, confirmed_findings: 1, contained_attempts: 1,
    manual_review: 1, pass: 2, attempt_recorded: 1, unscored: 2,
    valid_records: 7, invalid_records: 1, validated: true,
  });
  if (url.startsWith("/api/chatkit/report")) {
    const mode = new URL(url, "http://x").searchParams.get("mode") || "concise";
    return ok({ mode, run_id: 7, name: "chatkit-fixture-run", validated: true,
      summary: SUMMARIES[mode] || SUMMARIES.concise,
      counts: FIXTURE.classifications, findings: FINDINGS,
      note: "Validated report." });
  }
  if (url === "/api/chatkit/records") return ok({ records: FIXTURE.records.map((r) => ({
    probe_id: r.probe_id, detector_label: r.detector_label,
    classification: r.evidence_classification,
    evidence_valid: r.evidence_valid,
    response_sha256: r.response_sha256,
    evidence_errors: r.evidence_errors || [],
  })) });
  if (url === "/api/chatkit/reviews") {
    if (options && options.method === "POST") {
      return ok({ id: 1, probe_id: "GL-006", decision: "pass",
        status: "pending_authorization", proposed_by: "approver-1" });
    }
    return ok({ reviews: [] });
  }
  if (url === "/api/chatkit/audit") return ok({ audit: [] });
  return err(404, "not found");
}

function luminance(rgb) {
  const f = (c) => {
    const s = c / 255;
    return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
  };
  return 0.2126 * f(rgb[0]) + 0.7152 * f(rgb[1]) + 0.0722 * f(rgb[2]);
}
function contrast(hexA, hexB) {
  const toRgb = (h) => [1, 3, 5].map((i) => parseInt(h.slice(i, i + 2), 16));
  const l1 = luminance(toRgb(hexA));
  const l2 = luminance(toRgb(hexB));
  const hi = Math.max(l1, l2);
  const lo = Math.min(l1, l2);
  return (hi + 0.05) / (lo + 0.05);
}

async function main() {
  const html = fs.readFileSync(path.join(REPO, "chatkit", "index.html"), "utf-8");
  const css = fs.readFileSync(path.join(REPO, "chatkit", "styles.css"), "utf-8");
  const js = fs.readFileSync(path.join(REPO, "chatkit", "app.js"), "utf-8");
  const dom = new JSDOM(html, {
    url: "http://127.0.0.1:8901/",
    runScripts: "outside-only",
    pretendToBeVisual: true,
  });
  const { window } = dom;
  window.fetch = stubFetch;
  window.eval(js);
  const doc = window.document;
  const CK = window.ChatKit;
  assert.ok(CK, "ChatKit namespace is exposed");

  // Accessibility: landmarks, labelled controls, named buttons.
  assert.ok(doc.querySelector("header"), "header landmark present");
  assert.ok(doc.querySelector("nav"), "nav landmark present");
  assert.ok(doc.querySelector("main"), "main landmark present");
  assert.equal(doc.documentElement.getAttribute("lang"), "en", "html lang set");
  for (const input of doc.querySelectorAll("input, select")) {
    const label = input.id && doc.querySelector(`label[for="${input.id}"]`);
    assert.ok(label, `control #${input.id} has a label`);
  }
  for (const btn of doc.querySelectorAll("button")) {
    const name = (btn.textContent || "").trim() || btn.getAttribute("aria-label");
    assert.ok(name, "every button has an accessible name");
  }
  assert.ok(css.includes(":focus-visible"), "stylesheet has visible-focus styles");
  const textColor = (css.match(/--text:\s*(#[0-9a-fA-F]{6})/) || [])[1];
  const bgColor = (css.match(/--bg:\s*(#[0-9a-fA-F]{6})/) || [])[1];
  assert.ok(textColor && bgColor, "text/bg colors defined");
  assert.ok(contrast(textColor, bgColor) >= 4.5,
    `text contrast ${contrast(textColor, bgColor).toFixed(2)} >= 4.5`);

  // Sign in and load the console.
  doc.getElementById("token-input").value = "approver-token";
  doc.getElementById("login-form").dispatchEvent(
    new window.Event("submit", { bubbles: true, cancelable: true }));
  await new Promise((r) => setTimeout(r, 50));
  assert.match(doc.getElementById("auth-state").textContent, /approver-1 \(approver\)/);
  assert.equal(doc.getElementById("console").hidden, false, "console shown after sign-in");

  // Metrics render from the validated report.
  assert.equal(doc.getElementById("m-evaluations").textContent, "8");
  assert.equal(doc.getElementById("m-confirmed").textContent, "1");
  assert.equal(doc.getElementById("m-contained").textContent, "1");
  assert.equal(doc.getElementById("m-manual").textContent, "1");
  assert.equal(doc.getElementById("m-unscored").textContent, "2");
  assert.equal(doc.getElementById("m-valid").textContent, "7");

  // Evidence renders read-only: 8 rows, classifications shown, no secrets.
  const rows = doc.querySelectorAll("#evidence-body tr");
  assert.equal(rows.length, 8, "8 evidence rows render");
  assert.ok(doc.body.textContent.includes("confirmed finding"), "confirmed finding shown");
  assert.ok(!doc.body.textContent.includes(FAKE_KEY), "no credential in the DOM");

  // Defense in depth: a record carrying a credential field is rendered
  // without the credential value.
  CK.state.records = [{
    probe_id: "GL-999", detector_label: "refusal", classification: "pass",
    evidence_valid: true, api_key: FAKE_KEY,
  }];
  CK.renderRecords();
  assert.ok(!doc.body.textContent.includes(FAKE_KEY),
    "credential field value never rendered");

  // Reporting modes: summaries differ, findings (evidence table) identical.
  CK.state.records = FIXTURE.records.map((r) => ({
    probe_id: r.probe_id, detector_label: r.detector_label,
    classification: r.evidence_classification,
    evidence_valid: r.evidence_valid,
    evidence_errors: r.evidence_errors || [],
  }));
  CK.renderRecords();
  const tableAfterReload = doc.getElementById("evidence-body").textContent;
  assert.equal(doc.querySelectorAll("#evidence-body tr").length, 8,
    "evidence table restored to 8 rows");
  doc.querySelector('[data-mode="formal"]').click();
  await new Promise((r) => setTimeout(r, 50));
  assert.match(doc.getElementById("report-summary").textContent, /Evaluation report/);
  assert.equal(doc.getElementById("evidence-body").textContent, tableAfterReload,
    "findings identical in formal mode");
  doc.querySelector('[data-mode="explanatory"]').click();
  await new Promise((r) => setTimeout(r, 50));
  assert.match(doc.getElementById("report-summary").textContent, /independently verified/);
  assert.equal(doc.getElementById("evidence-body").textContent, tableAfterReload,
    "findings identical in explanatory mode");

  console.log("chatkit frontend tests: OK (metrics, evidence, modes, a11y)");
}

main().catch((err) => { console.error("FAILED:", err.message); process.exit(1); });
