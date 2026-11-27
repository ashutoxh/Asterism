const leaseLabels = {
  leased: "Lease active",
  succeeded: "Succeeded",
  failed: "Failed",
  expired: "Lease expired",
  cancelled: "Cancelled",
};

const timestamp = new Intl.DateTimeFormat("en", {
  dateStyle: "medium",
  timeStyle: "medium",
  timeZone: "UTC",
});

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function dateLabel(value) {
  return value ? `${timestamp.format(new Date(value))} UTC` : "";
}

function statusText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function details(rows) {
  const list = element("dl", "engineering-details");
  for (const [label, value, isCode] of rows) {
    if (value === undefined || value === null || value === "") continue;
    const item = element("div");
    const description = element("dd");
    description.append(isCode ? element("code", "", value) : document.createTextNode(value));
    item.append(element("dt", "", label), description);
    list.append(item);
  }
  return list;
}

function stage(title, contents) {
  const item = element("li", "engineering-stage");
  item.append(element("h3", "", title), ...contents);
  return item;
}

function traceBody(trace) {
  const list = element("ol", "engineering-stages");
  list.setAttribute("role", "list");
  list.append(
    stage("Claim and entities", [
      element("p", "engineering-statement", trace.statement),
      details([
        ["Claim revision ID", trace.claim_revision_id, true],
        [`${trace.subject.name} entity ID`, trace.subject.id, true],
        [`${trace.work.name} entity ID`, trace.work.id, true],
        ["Published", dateLabel(trace.published_at)],
      ]),
    ]),
    stage("Review decision", [details([
      ["Decision ID", trace.decision_id, true],
      ["Review basis", trace.review_basis, true],
      ["Reviewed", dateLabel(trace.reviewed_at)],
    ])]),
    stage("Exact source excerpt", [
      element("blockquote", "engineering-quotation", trace.quotation),
      details([
        ["Evidence ID", trace.evidence_id, true],
        ["Character offsets", `${trace.start_offset}–${trace.end_offset}`],
      ]),
    ]),
    stage("Captured snapshot", [details([
      ["Snapshot ID", trace.snapshot_id, true],
      ["Source locator", trace.locator, true],
      ["SHA-256", trace.sha256, true],
      ["Source published", trace.source_published_on],
      ["Captured", dateLabel(trace.captured_at)],
    ])]),
  );
  return list;
}

function batchBody(batch) {
  return details([
    ["Batch ID", batch.id, true],
    ["Run ID", batch.run_id, true],
    ["Scope ID", batch.scope_id, true],
    ["Queued", dateLabel(batch.created_at)],
    ["Cancelled", dateLabel(batch.cancelled_at)],
    ["Worker limit", batch.max_workers],
    ["Budget (units)", batch.budget_units],
    ["Reserved", batch.reserved_units],
    ["Spent", batch.spent_units],
    ["Remaining", batch.remaining_units],
    ["Tasks", batch.task_count],
    ["Active assignments", batch.active_tasks],
    ["Pending", batch.pending_tasks],
    ["Completed", batch.completed_tasks],
    ["Failed", batch.failed_tasks],
    ["Cancelled tasks", batch.cancelled_tasks],
    ["Retries", batch.retry_count],
  ]);
}

function attemptRow(attempt, expanded) {
  const item = element("li", "engineering-attempt");
  const detail = element("details");
  detail.dataset.attempt = attempt.id;
  detail.open = expanded;
  const summary = element("summary", "engineering-attempt-summary");
  const label = attempt.attempt_no > 1 ? `Attempt ${attempt.attempt_no} · Retry` : "Attempt 1";
  const status = element("span", "engineering-lease", leaseLabels[attempt.effective_status] || attempt.effective_status);
  status.dataset.lease = attempt.effective_status;
  const leased = element("time", "engineering-leased-at", dateLabel(attempt.leased_at));
  leased.dateTime = attempt.leased_at;
  summary.append(element("span", "", label), status, leased);
  detail.append(summary, details([
    ["Task ID", attempt.task_id, true],
    ["Attempt / lease ID", attempt.id, true],
    ["Lease expires", dateLabel(attempt.expires_at)],
    ["Settled", dateLabel(attempt.finished_at)],
    ["Recorded state", attempt.status !== attempt.effective_status ? leaseLabels[attempt.status] : ""],
  ]));
  item.append(detail);
  return item;
}

export function createEngineering(ui, request) {
  const claim = ui["engineering-claim"];
  const tracePanel = ui["engineering-trace"];
  const traceStatus = ui["engineering-trace-status"];
  const batchPanel = ui["engineering-batch"];
  const timeline = ui["engineering-timeline"];
  const queueStatus = ui["engineering-queue-status"];
  let context = {active: false, revisionId: null, findings: null};
  let summary = null;
  let summaryRequest;
  let traceRequest;
  let refreshTimer;
  let expiryTimer;
  let selectedId = "";
  let recheckTrace = false;
  let dirty = true;
  let checkingAccess = false;
  let listedKey;
  let batchKey;

  function route(path) {
    return context.revisionId ? `${path}?revision=${encodeURIComponent(context.revisionId)}` : path;
  }

  function availableFindings() {
    const ids = new Set(context.findings?.map((finding) => finding.claim_revision_id));
    return (summary?.findings || []).filter((finding) => ids.has(finding.claim_revision_id));
  }

  function renderChoices() {
    const eligible = availableFindings();
    const key = JSON.stringify(eligible);
    if (key !== listedKey) {
      listedKey = key;
      claim.replaceChildren(new Option("Choose a finding", ""), ...eligible.map((finding) => (
        new Option(finding.statement, finding.claim_revision_id)
      )));
    }
    claim.value = eligible.some((finding) => finding.claim_revision_id === selectedId) ? selectedId : "";
    claim.disabled = !eligible.length && document.activeElement !== claim;
  }

  function clearTrace(message) {
    traceRequest?.abort();
    traceRequest = undefined;
    tracePanel.replaceChildren();
    tracePanel.hidden = true;
    tracePanel.setAttribute("aria-busy", "false");
    traceStatus.classList.remove("sr-only");
    statusText(traceStatus, message);
  }

  function renderQueue(batch) {
    const key = JSON.stringify(batch);
    if (batchKey !== key) {
      batchKey = key;
      const focusedAttempt = timeline.contains(document.activeElement) ? document.activeElement.parentElement.dataset.attempt : null;
      const openAttempts = new Set([...timeline.querySelectorAll("details[open]")].map((row) => row.dataset.attempt));
      batchPanel.replaceChildren(...(batch ? [batchBody(batch)] : []));
      const ordered = [...(batch?.attempts || [])].sort((left, right) => (
        right.leased_at.localeCompare(left.leased_at) || right.id.localeCompare(left.id)
      ));
      timeline.replaceChildren(...ordered.map((attempt) => attemptRow(attempt, openAttempts.has(attempt.id))));
      batchPanel.hidden = !batch;
      timeline.hidden = !ordered.length;
      if (focusedAttempt) {
        const detail = [...timeline.querySelectorAll("details")].find((row) => row.dataset.attempt === focusedAttempt);
        (detail?.querySelector("summary") || ui["tab-engineering"]).focus({preventScroll: true});
      }
    }
    clearTimeout(expiryTimer);
    if (!context.active || !batch?.assignments?.length) return;
    const expiry = Math.min(...batch.assignments.map((attempt) => Date.parse(attempt.expires_at)));
    expiryTimer = setTimeout(refreshQueue, Math.max(100, expiry - Date.now() + 50));
  }

  function clearTimers() {
    clearTimeout(refreshTimer);
    clearTimeout(expiryTimer);
    refreshTimer = undefined;
  }

  function clearData() {
    clearTimers();
    summaryRequest?.abort();
    summaryRequest = undefined;
    selectedId = "";
    recheckTrace = false;
    checkingAccess = false;
    summary = null;
    dirty = true;
    clearTrace("");
    renderChoices();
    renderQueue(null);
  }

  function invalidate() {
    if (checkingAccess) return;
    checkingAccess = true;
    clearTimers();
    summaryRequest?.abort();
    summaryRequest = undefined;
    summary = summary ? {...summary, findings: []} : null;
    dirty = true;
    recheckTrace = Boolean(selectedId);
    clearTrace(recheckTrace ? "Checking trace access…" : "");
    renderChoices();
  }

  function refreshQueue() {
    if (!context.active || context.revisionId) return;
    dirty = true;
    scheduleSummary();
  }

  function scheduleSummary() {
    if (!context.active || !context.findings || checkingAccess || !dirty || refreshTimer !== undefined || summaryRequest) return;
    refreshTimer = setTimeout(() => {
      refreshTimer = undefined;
      loadSummary();
    }, 140);
  }

  async function loadSummary() {
    if (checkingAccess) return;
    const lookup = new AbortController();
    summaryRequest = lookup;
    dirty = false;
    if (!summary) statusText(queueStatus, "Loading queue…");
    try {
      const data = await request(route("/api/engineering"), "GET", lookup.signal);
      if (lookup !== summaryRequest) return;
      summary = data;
      renderChoices();
      renderQueue(data.batch);
      statusText(queueStatus, context.revisionId ? "Queue timeline is available in the current investigation."
        : !data.batch ? "No worker batch in the current approved scope."
        : !data.batch.attempts.length ? "No task attempts have been recorded for this batch."
        : "Latest batch · Attempts ordered by lease time");
      const authorized = availableFindings().some((finding) => finding.claim_revision_id === selectedId);
      if (selectedId && !authorized) {
        selectedId = "";
        recheckTrace = false;
        clearTrace("This finding is no longer available in this view.");
      } else if (selectedId && recheckTrace) {
        recheckTrace = false;
        selectClaim(selectedId);
      } else if (!selectedId) {
        statusText(traceStatus, availableFindings().length ? "Choose a finding to inspect its trace." : "No eligible findings in this view.");
      }
    } catch {
      if (lookup !== summaryRequest) return;
      summary = null;
      selectedId = "";
      recheckTrace = false;
      renderChoices();
      renderQueue(null);
      clearTrace("Claim traces are unavailable. Reopen Engineering to retry.");
      statusText(queueStatus, "Queue timeline is unavailable.");
    } finally {
      if (lookup === summaryRequest) {
        summaryRequest = undefined;
        scheduleSummary();
      }
    }
  }

  async function selectClaim(id) {
    if (!context.active || checkingAccess) return;
    if (!summary && id && context.findings?.some((finding) => finding.claim_revision_id === id)) {
      selectedId = id;
      recheckTrace = true;
      scheduleSummary();
      return;
    }
    selectedId = availableFindings().some((finding) => finding.claim_revision_id === id) ? id : "";
    claim.value = selectedId;
    clearTrace(selectedId ? "Loading claim trace…" : "Choose a finding to inspect its trace.");
    if (!selectedId) return;
    tracePanel.setAttribute("aria-busy", "true");
    const lookup = new AbortController();
    const requested = selectedId;
    traceRequest = lookup;
    try {
      const trace = await request(route(`/api/engineering/trace/${encodeURIComponent(requested)}`), "GET", lookup.signal);
      if (lookup !== traceRequest) return;
      tracePanel.replaceChildren(traceBody(trace));
      tracePanel.hidden = false;
      tracePanel.setAttribute("aria-busy", "false");
      traceStatus.classList.add("sr-only");
      statusText(traceStatus, "Claim trace available.");
    } catch (error) {
      if (lookup !== traceRequest) return;
      selectedId = "";
      claim.value = "";
      if (error.status === 404 || error.status === 403) {
        summary.findings = summary.findings.filter((finding) => finding.claim_revision_id !== requested);
        renderChoices();
        clearTrace("This finding is no longer available in this view.");
      } else {
        clearTrace("The claim trace is unavailable.");
      }
    }
  }

  function update(next) {
    const revisionChanged = next.revisionId !== context.revisionId;
    const opened = next.active && !context.active;
    context = next;
    if (revisionChanged || !next.findings) clearData();
    if (!next.active) {
      clearTimers();
      return;
    }
    if (!next.findings) {
      statusText(traceStatus, "Loading investigation…");
      statusText(queueStatus, "Loading investigation…");
      return;
    }
    if (checkingAccess) checkingAccess = false;
    if (selectedId && !next.findings.some((finding) => finding.claim_revision_id === selectedId)) {
      selectedId = "";
      recheckTrace = false;
      clearTrace("This finding is no longer available in this view.");
    }
    renderChoices();
    if (opened) dirty = true;
    if (!summary && !summaryRequest) {
      if (!traceStatus.textContent) statusText(traceStatus, "Loading eligible findings…");
      statusText(queueStatus, "Loading queue…");
    }
    scheduleSummary();
  }

  claim.addEventListener("change", () => selectClaim(claim.value));
  return {update, invalidate, refreshQueue, selectClaim};
}
