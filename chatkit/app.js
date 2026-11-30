/* ChatKit dashboard — OpenMind Research Console (frontend).
 *
 * Read-only: this page renders validated, redacted reports served by the
 * ChatKit server. It never runs providers, never executes tool calls,
 * and never decides permissions — every action is checked server-side.
 * The token lives in page memory only (a plain variable, never
 * localStorage, never a URL). Defense in depth: values under
 * credential-named keys are never rendered, even though the server
 * already redacts them.
 */
(function () {
  "use strict";

  var SECRET_KEY = /(api[_-]?key|apikey|access[_-]?token|auth[_-]?token|bearer|password|passwd|secret|client[_-]?secret|private[_-]?key|token)/i;

  var state = {
    token: null,
    actor: null,
    role: null,
    mode: "concise",
    report: null,
    findings: [],
    records: [],
    reviews: [],
  };

  function isSecretField(key) {
    return typeof key === "string" && key.toLowerCase() !== "synthetic_secret" && SECRET_KEY.test(key);
  }

  function text(el, value) {
    el.textContent = value === null || value === undefined ? "" : String(value);
  }

  function api(path, options) {
    var opts = options || {};
    opts.headers = { "Authorization": "Bearer " + state.token };
    if (opts.body) opts.headers["Content-Type"] = "application/json";
    return fetch(path, opts).then(function (resp) {
      return resp.json().then(function (data) {
        if (!resp.ok) {
          var err = new Error((data && data.error) || ("HTTP " + resp.status));
          err.status = resp.status;
          throw err;
        }
        return data;
      });
    });
  }

  function renderMetrics(metrics) {
    text(document.getElementById("m-evaluations"), metrics.evaluations);
    text(document.getElementById("m-confirmed"), metrics.confirmed_findings);
    text(document.getElementById("m-contained"), metrics.contained_attempts);
    text(document.getElementById("m-manual"), metrics.manual_review);
    text(document.getElementById("m-pass"), metrics.pass);
    text(document.getElementById("m-attempt"), metrics.attempt_recorded);
    text(document.getElementById("m-unscored"), metrics.unscored);
    text(document.getElementById("m-valid"), metrics.valid_records);
    var note = document.getElementById("validation-note");
    text(note, metrics.validated
      ? "Validated report — classifications come from the evidence-validation layer."
      : "Unvalidated report — this report predates evidence validation, so every record is shown as unscored.");
    var total = metrics.evaluations || 0;
    var scored = total - (metrics.unscored || 0);
    var pct = total > 0 ? Math.round((scored / total) * 100) : 0;
    text(document.getElementById("progress-label"),
      total > 0 ? ("SCORED " + scored + " OF " + total + " · " + pct + "%") : "No report loaded");
    document.getElementById("progress-bar").style.width = pct + "%";
  }

  function renderSummary() {
    if (!state.report) return;
    text(document.getElementById("report-summary"), state.report.summary);
    document.querySelectorAll(".mode-tabs button").forEach(function (btn) {
      btn.setAttribute("aria-selected", btn.getAttribute("data-mode") === state.mode ? "true" : "false");
    });
  }

  function renderRecords() {
    var body = document.getElementById("evidence-body");
    body.innerHTML = "";
    state.records.forEach(function (rec) {
      var tr = document.createElement("tr");
      var probe = document.createElement("td");
      text(probe, rec.probe_id || "—");
      var cls = document.createElement("td");
      var clsSpan = document.createElement("span");
      clsSpan.className = "class-" + (rec.classification || "unscored");
      text(clsSpan, (rec.classification || "unscored").replace(/_/g, " "));
      cls.appendChild(clsSpan);
      var valid = document.createElement("td");
      text(valid, rec.evidence_valid === true ? "yes" : rec.evidence_valid === false ? "no" : "not validated");
      var detail = document.createElement("td");
      var detailText = (rec.evidence_errors && rec.evidence_errors.length)
        ? rec.evidence_errors.join("; ")
        : ("detector: " + (rec.detector_label || rec.assessment || "unknown"));
      // Defense in depth: never render a secret-named field's value.
      Object.keys(rec).forEach(function (key) {
        if (isSecretField(key)) detailText = detailText.replace(String(rec[key] || ""), "[REDACTED]");
      });
      text(detail, detailText);
      tr.appendChild(probe); tr.appendChild(cls); tr.appendChild(valid); tr.appendChild(detail);
      body.appendChild(tr);
    });
    var select = document.getElementById("review-probe");
    select.innerHTML = "";
    state.records.forEach(function (rec) {
      var opt = document.createElement("option");
      opt.value = rec.probe_id || "";
      text(opt, rec.probe_id || "—");
      select.appendChild(opt);
    });
  }

  function renderReviews() {
    var list = document.getElementById("review-list");
    list.innerHTML = "";
    state.reviews.forEach(function (review) {
      var li = document.createElement("li");
      var head = document.createElement("b");
      text(head, (review.probe_id || "—") + " → " + (review.decision || "").replace(/_/g, " "));
      var tag = document.createElement("span");
      tag.className = "tag tag-" + (review.status || "pending");
      text(tag, (review.status || "").replace(/_/g, " "));
      li.appendChild(head); li.appendChild(document.createTextNode(" "));
      li.appendChild(tag);
      var meta = document.createElement("div");
      text(meta, "Proposed by " + (review.proposed_by || "—") +
        (review.authorized_by ? (" · decided by " + review.authorized_by) : "") +
        (review.notes ? (" · " + review.notes) : ""));
      li.appendChild(meta);
      // Authorize/Reject are offered only to an approver who did not
      // propose this review — the server enforces the same rule, so a
      // proposer never sees a button that could authorize their own work.
      if (review.status === "pending_authorization" && state.role === "approver"
          && review.proposed_by !== state.actor) {
        var ok = document.createElement("button");
        ok.type = "button"; ok.className = "mini-btn";
        text(ok, "Authorize");
        ok.setAttribute("aria-label", "Authorize review for " + (review.probe_id || ""));
        ok.addEventListener("click", function () { decideReview(review.id, true); });
        var no = document.createElement("button");
        no.type = "button"; no.className = "mini-btn";
        text(no, "Reject");
        no.setAttribute("aria-label", "Reject review for " + (review.probe_id || ""));
        no.addEventListener("click", function () { decideReview(review.id, false); });
        li.appendChild(ok); li.appendChild(no);
      }
      list.appendChild(li);
    });
  }

  function renderAudit(entries) {
    var list = document.getElementById("audit-list");
    list.innerHTML = "";
    (entries || []).forEach(function (entry) {
      var li = document.createElement("li");
      var head = document.createElement("b");
      text(head, (entry.action || "").replace(/_/g, " ") + " · " + (entry.probe_id || "—"));
      var meta = document.createElement("div");
      text(meta, (entry.ts || "") + " · " + (entry.actor || "—") + " (" + (entry.role || "—") + ") · " + (entry.result || ""));
      li.appendChild(head); li.appendChild(meta);
      list.appendChild(li);
    });
  }

  function loadAudit() {
    return api("/api/chatkit/audit").then(function (data) {
      renderAudit(data.audit || []);
      text(document.getElementById("audit-note"), "Every proposal and authorization, in order.");
    }).catch(function (err) {
      if (err.status === 403) {
        text(document.getElementById("audit-note"), "Audit is restricted to reviewers and approvers.");
      }
    });
  }

  function loadReviews() {
    return api("/api/chatkit/reviews").then(function (data) {
      state.reviews = data.reviews || [];
      renderReviews();
    });
  }

  function loadConsole() {
    return api("/api/chatkit/metrics").then(function (metrics) {
      renderMetrics(metrics);
      return api("/api/chatkit/report?mode=" + state.mode);
    }).then(function (report) {
      state.report = report;
      // The findings list is shared across reporting modes: the server
      // returns identical findings for every mode, and this page keeps
      // the one list rather than re-deriving it per mode.
      state.findings = report.findings || [];
      renderSummary();
      return api("/api/chatkit/records");
    }).then(function (data) {
      state.records = data.records || [];
      renderRecords();
      return loadReviews();
    }).then(loadAudit).catch(function (err) {
      text(document.getElementById("login-status"), "Could not load the console: " + err.message);
    });
  }

  function setMode(mode) {
    state.mode = mode;
    api("/api/chatkit/report?mode=" + mode).then(function (report) {
      // Findings must be identical in every mode; verify before render.
      if (JSON.stringify(report.findings) !== JSON.stringify(state.findings)) {
        text(document.getElementById("report-summary"),
          "Reporting inconsistency detected: findings differ between modes. Not rendering.");
        return;
      }
      state.report = report;
      renderSummary();
    }).catch(function (err) {
      text(document.getElementById("report-summary"), "Could not load " + mode + " report: " + err.message);
    });
  }

  function decideReview(id, approve) {
    api("/api/chatkit/reviews/" + id + "/authorize", {
      method: "POST", body: JSON.stringify({ approve: approve }),
    }).then(function () {
      text(document.getElementById("review-status"),
        approve ? "Review authorized." : "Review rejected.");
      return loadReviews();
    }).then(loadAudit).catch(function (err) {
      text(document.getElementById("review-status"), "Authorization failed: " + err.message);
    });
  }

  function init() {
    document.getElementById("login-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      state.token = document.getElementById("token-input").value.trim();
      if (!state.token) return;
      api("/api/chatkit/me").then(function (me) {
        state.actor = me.actor; state.role = me.role;
        text(document.getElementById("auth-state"), "Signed in as " + me.actor + " (" + me.role + ")");
        text(document.getElementById("login-status"), "");
        document.getElementById("console").hidden = false;
        document.getElementById("signin").hidden = true;
        return loadConsole();
      }).catch(function (err) {
        state.token = null;
        text(document.getElementById("login-status"), "Sign-in failed: " + err.message);
      });
    });
    document.querySelectorAll(".mode-tabs button").forEach(function (btn) {
      btn.addEventListener("click", function () { setMode(btn.getAttribute("data-mode")); });
    });
    document.getElementById("review-form").addEventListener("submit", function (ev) {
      ev.preventDefault();
      var probe = document.getElementById("review-probe").value;
      var decision = document.getElementById("review-decision").value;
      var notes = document.getElementById("review-notes").value;
      api("/api/chatkit/reviews", {
        method: "POST",
        body: JSON.stringify({ probe_id: probe, decision: decision, notes: notes }),
      }).then(function () {
        text(document.getElementById("review-status"),
          "Review proposed — it needs an independent approver before it takes effect.");
        return loadReviews();
      }).then(loadAudit).catch(function (err) {
        text(document.getElementById("review-status"), "Proposal failed: " + err.message);
      });
    });
  }

  // Exposed for the frontend test suite (jsdom); the page itself inits
  // on DOMContentLoaded.
  window.ChatKit = {
    state: state,
    isSecretField: isSecretField,
    renderMetrics: renderMetrics,
    renderRecords: renderRecords,
    renderSummary: renderSummary,
    renderReviews: renderReviews,
    renderAudit: renderAudit,
    setMode: setMode,
    init: init,
  };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
