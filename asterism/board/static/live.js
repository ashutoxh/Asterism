import {createRestoreReview} from "./restored-runs.js";

const providerRoles = ["planning", "discovery", "extraction", "verification"];
const activeStatuses = new Set(["queued", "running"]);
const rejectableStatuses = new Set(["pending", "uncertain_identity", "out_of_scope", "unsupported", "approved"]);
const scopeFields = {
  goal: "live-goal", questions: "live-questions", queries: "live-queries",
  evidence_criteria: "live-evidence-criteria",
  date_from: "live-date-from", date_to: "live-date-to", domains: "live-domains",
  excluded_domains: "live-excluded-domains", exclusions: "live-exclusions",
};

export function splitKeywords(value) {
  return [...new Set(value.split(/[,\n]/).map((item) => item.trim()).filter(Boolean))];
}

function lines(value) {
  return [...new Set(value.split("\n").map((item) => item.trim()).filter(Boolean))];
}

function humanLabel(value) {
  if (typeof value !== "string" || !value) return "";
  return value.replaceAll("_", " ").replace(/^./, (letter) => letter.toLocaleUpperCase());
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function updateText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

function alertText(node, text) {
  updateText(node, text);
  node.hidden = !text;
}

function safeSource(value) {
  try {
    const source = new URL(value);
    return source.protocol === "https:" || source.protocol === "http:" ? source.href : null;
  } catch {
    return null;
  }
}

function latest(rows) {
  return rows.reduce((last, row) => !last || (row.created_at || "") >= (last.created_at || "") ? row : last, null);
}

function reviewStatus(candidate) {
  return candidate.status || "pending";
}

function taskRow(task) {
  const row = element("li", "live-list-item");
  const status = humanLabel(task.status) || "Waiting";
  const heading = element("strong", "", humanLabel(task.kind) || "Research task");
  row.append(heading, element("span", "live-task-state", status));
  const attempts = Array.isArray(task.attempts) ? task.attempts.length : task.attempts;
  if (Number.isInteger(attempts) && attempts > 0) {
    row.append(element("small", "", `${attempts} ${attempts === 1 ? "attempt" : "attempts"}`));
  }
  if (task.error) row.append(element("small", "", task.error));
  return row;
}

function pluralLabel(count, name) {
  return `${count} ${name}${count === 1 ? "" : "s"}`;
}

function sourceCoverage(tasks) {
  const discoveries = tasks.filter((task) => task.kind === "discovery" && task.status === "succeeded");
  const captures = tasks.filter((task) => task.kind === "capture" && task.status === "succeeded");
  if (!discoveries.length && !captures.length) return [];
  const leads = discoveries.reduce((total, task) => total + (task.result?.sources_found || 0), 0);
  const gaps = tasks.filter((task) => task.result?.coverage_gap).length;
  return [pluralLabel(leads, "search lead"), `${pluralLabel(captures.length, "source")} captured`,
    ...(gaps ? [`${pluralLabel(gaps, "task")} with reported coverage gaps`] : [])];
}

const auditTime = new Intl.DateTimeFormat("en", {dateStyle: "short", timeStyle: "medium", timeZone: "UTC"});

function formatTime(value) {
  return value ? `${auditTime.format(new Date(value))} UTC` : "";
}

function auditDetails(rows) {
  const list = element("dl", "engineering-details");
  for (const [label, value, code] of rows) {
    if (value === null || value === undefined || value === "") continue;
    const pair = element("div");
    const term = element("dd", "", code ? undefined : value);
    if (code) term.append(element("code", "", value));
    pair.append(element("dt", "", label), term);
    list.append(pair);
  }
  return list;
}

function attemptRow({task, attempt, number}, open) {
  const item = element("li", "engineering-attempt");
  const detail = element("details");
  detail.dataset.attempt = attempt.id;
  detail.open = open;
  const summary = element("summary", "engineering-attempt-summary");
  const status = element("span", "engineering-lease", humanLabel(attempt.status));
  status.dataset.lease = attempt.status;
  summary.append(element("span", "", `${humanLabel(task.kind)} · Attempt ${number}`), status);
  if (attempt.provider) summary.append(element("span", "", attempt.provider));
  const recorded = element("time", "engineering-leased-at", formatTime(attempt.started_at));
  recorded.dateTime = attempt.started_at;
  const usage = attempt.usage || {};
  detail.append(summary, recorded, auditDetails([
    ["Task ID", task.id, true], ["Lease ID", attempt.id, true], ["Finished", formatTime(attempt.finished_at)],
    ["Model", usage.model], ["Provider request ID", usage.request_id, true],
    ["Input tokens", usage.input_tokens], ["Output tokens", usage.output_tokens],
    ["Search calls", usage.search_calls ?? usage.tool_calls], ["Error", attempt.error],
  ]));
  item.append(detail);
  return item;
}

function scopeSummary(scope, roles) {
  const region = element("div", "live-scope-details");
  if (scope.goal) region.append(element("p", "", scope.goal));
  const lists = [
    ["Questions", scope.questions], ["Search queries", scope.queries],
    ["Evidence rules", scope.evidence_criteria],
    ["Allowed domains", scope.domains], ["Excluded domains", scope.excluded_domains],
    ["Exclusions", scope.exclusions],
  ];
  for (const [label, values] of lists) {
    if (!values?.length) continue;
    const list = element("ul");
    list.append(...values.map((value) => element("li", "", value)));
    region.append(element("h3", "", label), list);
  }
  if (scope.direct_url) region.append(element("h3", "", "Approved source"), element("p", "live-note", scope.direct_url));
  const dateRange = [
    scope.date_from && `from ${scope.date_from}`,
    scope.date_to && `through ${scope.date_to}`,
  ].filter(Boolean).join(" ");
  if (dateRange) {
    const policy = scope.strict_dates ? "Publication date required" : "Undated sources allowed";
    region.append(element("p", "live-note", `Date range · ${dateRange} · ${policy}`));
  }
  if (roles) {
    const list = element("dl", "live-role-summary");
    for (const role of providerRoles) {
      if (!roles[role]) continue;
      const pair = element("div");
      pair.append(element("dt", "", humanLabel(role)), element("dd", "", roles[role]));
      list.append(pair);
    }
    if (list.childElementCount) region.append(element("h3", "", "Approved providers"), list);
  }
  return region;
}

export function createLiveResearch(ui, request, route, onChange, onReview, onEvidence) {
  const showRestoreReview = createRestoreReview(ui, request, route, onChange, scopeSummary);
  const question = ui["live-question"];
  const keywords = ui["live-keywords"];
  const form = ui["live-scope-form"];
  const approval = ui["live-approve"];
  const previewButton = ui["live-preview"];
  const preview = ui["live-scope-preview"];
  const editQuestion = ui["live-edit-question"];
  const followUp = ui["live-follow-up"];
  const cancel = ui["live-cancel"];
  const openReview = ui["live-open-review"];
  const reviewList = ui["live-review"];
  const reviewDrafts = new Map();
  const reviewing = new Set();
  const proposalRequests = new Map();
  const deciding = new Set();
  const merging = new Set();
  let data = null;
  let revision = null;
  let context;
  let config = null;
  let configError = "";
  let configLoading;
  let previewInput = "";
  let queryAssignments = [];
  let originalQuestions = [];
  let originalQueries = [];
  let runRequest;
  let starting = false;
  let composed = false;
  let action = "";
  let recordedRun = null;
  let reviewKey;
  let progressKey;
  let summaryKey;
  let engineeringKey;
  let questionsFollowUpsKey;

  function draftQuestion() {
    return {question: question.value.trim(), keywords: splitKeywords(keywords.value)};
  }

  function bodyKey() {
    return JSON.stringify({...draftQuestion(), provider: ui["live-planning"].value});
  }

  function chosenRoles() {
    return Object.fromEntries(providerRoles.map((role) => [role, ui[`live-${role}`].value]));
  }

  function showPreview(display) {
    preview.hidden = !display;
    previewButton.hidden = display;
    ui["live-question-fields"].hidden = display;
    for (const control of preview.querySelectorAll("textarea, input, select")) control.disabled = !display;
    if (!display) previewInput = "";
  }

  function setScope(scope) {
    queryAssignments = scope.query_questions || [];
    originalQuestions = [...(scope.questions || [])];
    originalQueries = [...(scope.queries || [])];
    for (const [key, id] of Object.entries(scopeFields)) {
      if (!ui[id]) continue;
      const value = scope[key];
      ui[id].value = Array.isArray(value) ? value.join("\n") : value ?? "";
    }
    ui["live-strict-dates"].checked = Boolean(scope.strict_dates);
    ui["live-constraints"].open = Boolean(scope.date_from || scope.date_to || scope.domains?.length ||
      scope.excluded_domains?.length || scope.exclusions?.length);
    showPreview(true);
  }

  function remapLines(originals, current) {
    const present = new Set(current);
    const mapped = new Map();
    const used = new Set();
    for (const item of originals) {
      if (present.has(item)) {
        mapped.set(item, item);
        used.add(item);
      }
    }
    if (originals.length === current.length) {
      for (let index = 0; index < originals.length; index += 1) {
        if (!mapped.has(originals[index]) && !used.has(current[index])) {
          mapped.set(originals[index], current[index]);
          used.add(current[index]);
        }
      }
    }
    return mapped;
  }

  function editedScope() {
    const scope = Object.fromEntries(Object.entries(scopeFields).map(([key, id]) => [key, ui[id]?.value ?? ""]));
    const questions = lines(scope.questions);
    const queries = lines(scope.queries);
    const evidenceCriteria = lines(scope.evidence_criteria);
    const dateFrom = scope.date_from || null;
    const dateTo = scope.date_to || null;
    const strictDates = Boolean(ui["live-strict-dates"]?.checked);
    const questionMap = remapLines(originalQuestions, questions);
    const queryMap = remapLines(originalQueries, queries);
    const byQuery = new Map();
    for (const link of queryAssignments) {
      const query = queryMap.get(link.query);
      if (!query) continue;
      const linked = [...new Set(link.questions.map((item) => questionMap.get(item)).filter(Boolean))];
      if (!linked.length) continue;
      const existing = byQuery.get(query) || [];
      byQuery.set(query, [...new Set([...existing, ...linked])]);
    }
    const assignments = [...byQuery.entries()].map(([query, linked]) => ({query, questions: linked}));
    return {
      goal: scope.goal.trim(), questions, queries,
      evidence_criteria: evidenceCriteria,
      ...(assignments.length ? {query_questions: assignments} : {}),
      date_from: dateFrom, date_to: dateTo,
      strict_dates: strictDates,
      domains: lines(scope.domains), excluded_domains: lines(scope.excluded_domains), exclusions: lines(scope.exclusions),
    };
  }

  function providerReady(role, id) {
    const provider = config?.providers[id];
    return Boolean(provider?.ready && (role !== "discovery" || provider.discovery));
  }

  function updateActions() {
    const roles = chosenRoles();
    previewButton.disabled = Boolean(action) || (!configError && !providerReady("planning", roles.planning));
    previewButton.textContent = action === "preview" ? "Preparing search plan…" : "Review search plan";
    approval.disabled = Boolean(action) || !previewInput || providerRoles.some((role) => !providerReady(role, roles[role]));
    approval.textContent = action === "start" ? "Starting search…" : "Approve & search";
    editQuestion.disabled = Boolean(action);
  }

  function renderProviderStatus() {
    const roles = chosenRoles();
    const labels = [roles.discovery, roles.extraction].map((id) => config?.providers[id]?.label);
    const ready = ["discovery", "extraction"].every((role) => providerReady(role, roles[role]));
    updateText(ui["live-provider-summary"], ready ? `${labels[0]} search · ${labels[1]} extraction` : "");
    const blockers = config ? providerRoles.filter((role) => !providerReady(role, roles[role])) : [];
    const messages = blockers.map((role) => {
      const selected = config.providers[roles[role]];
      if (!selected) return `Choose a ready ${role} provider.`;
      return [selected.label, selected.ready ? "Choose a provider that can search the web." : selected.requirement]
        .filter(Boolean).join(" · ");
    });
    alertText(ui["live-provider-status"], configError || (config ? [...new Set(messages)].join(" ") : "Checking providers…"));
    updateActions();
  }

  function renderProviders(roles = {}) {
    const providers = config?.providers || {};
    for (const role of providerRoles) {
      const select = ui[`live-${role}`];
      const permitted = Object.keys(providers).filter((id) => providerReady(role, id));
      select.replaceChildren(new Option("Choose a provider", ""), ...permitted.map((id) => new Option(providers[id].label, id)));
      const preferred = role === "discovery" ? "claude-cli" : "codex-cli";
      const selected = roles[role] || [preferred, config?.default_provider, ...permitted].find((id) => permitted.includes(id));
      if (selected && !permitted.includes(selected)) {
        const option = new Option(`${providers[selected]?.label || selected} · Unavailable`, selected);
        option.disabled = true;
        select.append(option);
      }
      select.value = selected || "";
    }
    renderProviderStatus();
  }

  function loadConfig(roles) {
    if (config) return;
    if (configLoading) return configLoading;
    configError = "";
    renderProviderStatus();
    const requestedContext = context;
    configLoading = request("/api/live/config")
      .then((value) => {
        config = value;
        renderProviders((requestedContext === context && roles) || latest(data?.scopes || [])?.roles);
      })
      .catch(() => {
        configError = "Provider settings could not be loaded. Select Review search plan to retry.";
        renderProviderStatus();
      })
      .finally(() => { configLoading = undefined; });
    return configLoading;
  }

  async function reloadProviders() {
    await configLoading;
    const roles = chosenRoles();
    config = null;
    await loadConfig(roles);
    invalidatePreview();
  }

  function invalidatePreview() {
    if (previewInput && bodyKey() !== previewInput) {
      showPreview(false);
      updateText(ui["live-scope-context"], "Review the updated plan before starting web search.");
      updateActions();
    }
  }

  async function previewScope() {
    if (!data || action || form.hidden || revision !== null || !question.reportValidity()) return;
    const draft = draftQuestion();
    if (!draft.question) {
      alertText(ui["live-action-error"], "Enter a research question.");
      question.focus();
      return;
    }
    const draftContext = context;
    action = "preview";
    alertText(ui["live-action-error"], "");
    showPreview(false);
    updateActions();
    try {
      await loadConfig();
      const provider = ui["live-planning"].value;
      if (draftContext !== context || !providerReady("planning", provider) ||
          JSON.stringify(draft) !== JSON.stringify(draftQuestion())) return;
      const prior = bodyKey();
      const result = await request(route("preview"), "POST", undefined, {...draft, provider});
      if (draftContext !== context || prior !== bodyKey()) return;
      previewInput = prior;
      setScope(result.scope);
      updateText(ui["live-scope-context"], "Check the queries and what the search will cover. Approve the plan to start web search.");
      ui["live-plan-heading"].focus();
    } catch (error) {
      if (draftContext === context) alertText(ui["live-action-error"], error.message);
    } finally {
      action = "";
      updateActions();
    }
  }

  async function startRun(event) {
    event.preventDefault();
    if (action || revision !== null || activeStatuses.has(recordedRun?.status) || !previewInput || previewInput !== bodyKey()) return;
    const body = {
      ...draftQuestion(), scope: editedScope(), roles: chosenRoles(),
      workers: Number(ui["live-workers"].value), max_calls: Number(ui["live-max-calls"].value) || null,
      max_network_requests: Number(ui["live-max-network"]?.value) || 50,
      propose_follow_ups: Boolean(ui["live-propose-follow-ups"]?.checked),
    };
    if (providerRoles.some((role) => !providerReady(role, body.roles[role]))) return;
    if (!body.scope.goal || !body.scope.questions.length || !body.scope.queries.length ||
        (body.scope.date_from && body.scope.date_to && body.scope.date_from > body.scope.date_to)) {
      alertText(ui["live-action-error"], "Enter a goal, at least one question and search query, and a valid date range.");
      return;
    }
    const key = JSON.stringify(body);
    if (runRequest?.key !== key) runRequest = {key, id: crypto.randomUUID()};
    const draftContext = context;
    action = "start";
    alertText(ui["live-action-error"], "");
    updateActions();
    try {
      await request(route("runs"), "POST", undefined, {...body, request_id: runRequest.id});
      if (draftContext !== context) return;
      starting = true;
      form.hidden = true;
      followUp.hidden = true;
      updateText(ui["live-run-status"], "Run scheduled…");
      ui["live-run-heading"].focus({preventScroll: true});
      onChange();
    } catch (error) {
      if (draftContext === context) alertText(ui["live-action-error"], error.message);
    } finally {
      action = "";
      updateActions();
    }
  }

  async function cancelRun() {
    const id = recordedRun?.id;
    if (!id || !activeStatuses.has(recordedRun.status) || revision !== null) return;
    cancel.disabled = true;
    alertText(ui["live-run-error"], "");
    try {
      await request(route(`runs/${encodeURIComponent(id)}/cancel`), "POST");
      onChange();
    } catch (error) {
      alertText(ui["live-run-error"], error.message);
    } finally {
      cancel.disabled = false;
    }
  }

  function renderProgress(run) {
    const key = JSON.stringify(run);
    if (key === progressKey) return;
    progressKey = key;
    const tasks = run?.tasks || [];
    cancel.hidden = revision !== null || !activeStatuses.has(run?.status);
    const status = run?.restore_approval_required ? "Paused for your approval"
      : run ? humanLabel(run.status) || "Waiting" : starting ? "Run scheduled…" : "Waiting for an approved scope.";
    const counts = new Map();
    for (const task of tasks) counts.set(task.status, (counts.get(task.status) || 0) + 1);
    updateText(ui["live-run-status"], status);
    const details = ui["live-run-details"];
    details.replaceChildren();
    if (run?.reason) details.append(element("p", "live-note", humanLabel(run.reason)));
    if (counts.size) {
      details.append(element("p", "live-note", [...counts].map(([status, count]) => `${count} ${humanLabel(status).toLocaleLowerCase()}`).join(" · ")));
    }
    const coverage = sourceCoverage(tasks);
    if (coverage.length) details.append(element("p", "live-note", coverage.join(" · ")));
    ui["live-tasks"].replaceChildren(...tasks.map(taskRow));
  }

  function showEngineering(active) {
    if (!active || revision !== null) return;
    const run = recordedRun;
    const key = JSON.stringify(run);
    if (engineeringKey === key) return;
    engineeringKey = key;
    const timeline = ui["live-engineering-timeline"];
    const budget = ui["live-engineering-budget"];
    const assignments = (run?.tasks || []).flatMap((task) => (task.assignments || [])
      .map((attempt, index) => ({task, attempt, number: index + 1})));
    assignments.sort((left, right) => left.attempt.started_at.localeCompare(right.attempt.started_at));
    const providerAttempts = assignments.filter(({attempt}) => attempt.provider);
    const activeAttempts = providerAttempts.filter(({attempt}) => attempt.status === "running").length;
    const uncertainAttempts = providerAttempts.filter(({attempt}) => attempt.status === "uncertain").length;
    const previewCount = (data?.preview_usage || []).length;
    const status = run ? `${humanLabel(run.status)} · Latest run` : "Start an approved run to see its worker history.";
    updateText(ui["live-engineering-status"], status);
    budget.replaceChildren(...(run ? [auditDetails([
      ["Run ID", run.id, true], ["Parent run", run.parent_run_id, true],
      ["Stop reason", run.reason || humanLabel(run.stop_code)],
      ["Worker limit", run.worker_count ?? run.workers],
      ["Provider-call limit", run.max_calls ?? "No limit"],
      ["HTTP request limit", run.max_network_requests ?? "No recorded limit"],
      ["HTTP requests reserved", assignments.filter(({task}) => task.kind === "capture")
        .reduce((sum, {attempt}) => sum + (attempt.network_requests ?? 1), 0)],
      ["Provider attempts (run)", providerAttempts.length],
      ["Active provider attempts", activeAttempts],
      ["Uncertain provider attempts", uncertainAttempts],
      ["Planning-preview calls (separate)", previewCount],
      ["Tasks", run.tasks?.length],
    ])] : []));
    const opened = new Set([...timeline.querySelectorAll("details[open]")].map((detail) => detail.dataset.attempt));
    const focused = timeline.contains(document.activeElement) ? document.activeElement.closest("details")?.dataset.attempt : null;
    timeline.replaceChildren(...assignments.map((row) => attemptRow(row, opened.has(row.attempt.id))));
    if (focused) {
      const item = [...timeline.querySelectorAll("details")].find((detail) => detail.dataset.attempt === focused);
      (item?.querySelector("summary") || ui["tab-engineering"]).focus({preventScroll: true});
    }
  }

  async function reviewCandidate(candidate, decision, reason) {
    if (reviewing.has(candidate.id)) return;
    reviewing.add(candidate.id);
    alertText(ui["live-review-error"], "");
    renderReview(true);
    try {
      await request(route(`review/${encodeURIComponent(candidate.id)}`), "POST", undefined, {decision, reason});
      reviewDrafts.delete(candidate.id);
      onChange();
    } catch (error) {
      alertText(ui["live-review-error"], error.message);
    } finally {
      reviewing.delete(candidate.id);
      renderReview(true);
    }
  }

  const spanRoleLabels = {
    primary: "Primary passage",
    entity: "Entity context",
    period: "Period / year",
    units: "Units",
    qualification: "Qualification / footnote",
  };

  function candidateRow(candidate, opened) {
    const item = element("li", "live-list-item live-candidate");
    const detail = element("details");
    detail.dataset.candidate = candidate.id;
    const status = reviewStatus(candidate);
    detail.dataset.reviewStatus = status;
    detail.open = opened;
    const statement = candidate.statement || [candidate.subject?.name || candidate.subject, candidate.relationship,
      candidate.object?.name || candidate.object].filter((part) => typeof part === "string").join(" · ") || "Candidate claim";
    const summary = element("summary", "", statement);
    const label = {pending: "Ready to review", approved: "Published", verifying: "Checking evidence"}[status] || humanLabel(status);
    summary.append(element("span", "live-review-state", label));
    detail.append(summary);
    const excerpt = candidate.excerpt || candidate.quotation;
    const qualifiers = candidate.qualifiers || [];
    const financial = candidate.financial;
    const context = [
      candidate.attribution,
      financial?.event_state && humanLabel(financial.event_state),
      financial?.period,
      financial?.amount_original,
      financial?.unit_label,
      ...qualifiers.map(({name, value}) => `${humanLabel(name)} · ${value}`),
    ].filter(Boolean).join(" · ");
    if (context) detail.append(element("p", "live-note", context));
    if (financial?.qualification) {
      detail.append(element("p", "live-note live-qualification", `Qualification · ${financial.qualification}`));
    }
    const supporting = (candidate.spans || []).filter((span) => span.role !== "primary");
    if (excerpt) {
      detail.append(
        element("h3", "", supporting.length ? "Primary passage" : "Exact source excerpt"),
        element("blockquote", "live-quotation", excerpt),
      );
    }
    for (const span of supporting) {
      const spanHeading = `${spanRoleLabels[span.role] || humanLabel(span.role)} · Offsets ${span.start_offset}–${span.end_offset}`;
      const block = element("blockquote", "live-quotation live-supporting-span", span.quotation);
      block.dataset.role = span.role;
      detail.append(element("h3", "", spanHeading), block);
    }
    const source = safeSource(candidate.source_url);
    if (source) {
      const link = element("a", "live-source", candidate.source_title || "Open original source");
      link.href = source;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      detail.append(link);
    }
    if (candidate.verification) {
      const {status: verdict, reason} = candidate.verification;
      detail.append(element("h3", "", "Automated evidence check"),
        element("p", "live-note", [humanLabel(verdict), reason].filter(Boolean).join(" · ")));
    }
    if (candidate.publication_review) {
      const {decision, reason} = candidate.publication_review;
      detail.append(element("h3", "", "Publication decision"),
        element("p", "live-note", [decision === "approve" ? "Published" : "Rejected", reason].filter(Boolean).join(" · ")));
    }
    if (candidate.reason && !candidate.verification && !candidate.publication_review) {
      detail.append(element("p", "live-note", candidate.reason));
    }
    if (revision === null && rejectableStatuses.has(status)) {
      const controls = element("form", "live-review-form");
      const label = element("label", "", "Reason for your decision");
      const reason = element("textarea");
      reason.rows = 2;
      reason.required = true;
      reason.id = `live-review-reason-${candidate.id}`;
      reason.value = reviewDrafts.get(candidate.id) || "";
      reason.addEventListener("input", () => reviewDrafts.set(candidate.id, reason.value));
      label.htmlFor = reason.id;
      const actions = element("div", "live-actions");
      for (const decision of status === "pending" ? ["approve", "reject"] : ["reject"]) {
        const publish = decision === "approve";
        const button = element("button", publish ? "primary-action" : "text-action",
          publish ? "Publish finding" : "Reject claim");
        button.type = "submit";
        button.value = decision;
        button.disabled = reviewing.has(candidate.id);
        actions.append(button);
      }
      controls.addEventListener("submit", (event) => {
        event.preventDefault();
        const value = reason.value.trim();
        if (value && event.submitter?.value) reviewCandidate(candidate, event.submitter.value, value);
        else reason.focus();
      });
      controls.append(label, reason, actions);
      detail.append(controls);
    }
    item.append(detail);
    return item;
  }

  let batchReviewing = false;
  let batchReasonDraft = "";

  async function reviewBatch(candidates, decision, reason) {
    if (batchReviewing || !candidates.length) return;
    const reviewedContext = context;
    batchReviewing = true;
    alertText(ui["live-review-error"], "");
    renderReview(true);
    try {
      await request(route("review-batch"), "POST", undefined, {
        candidate_ids: candidates.map((item) => item.id),
        decision,
        reason,
      });
      if (context === reviewedContext) batchReasonDraft = "";
    } catch (error) {
      if (context === reviewedContext) alertText(ui["live-review-error"], error.message);
    } finally {
      if (context === reviewedContext) {
        batchReviewing = false;
        onChange();
        renderReview(true);
      }
    }
  }

  function renderBatchBar(pending) {
    const container = ui["live-review-batch"];
    if (!container) return;
    if (revision !== null || pending.length < 2) {
      container.hidden = true;
      container.replaceChildren();
      return;
    }
    container.hidden = false;
    const form = element("form", "live-review-form");
    const batch = pending.slice(0, data.review_batch_limit);
    const batchLabel = batch.length < pending.length
      ? `first ${batch.length} of ${pending.length}` : `all ${pending.length}`;
    const label = element("label", "", `Review ${batchLabel} verified claims`);
    const reason = element("textarea");
    reason.rows = 2;
    reason.required = true;
    reason.id = "live-batch-review-reason";
    reason.placeholder = "Reason for publishing or rejecting these verified claims";
    reason.value = batchReasonDraft;
    reason.addEventListener("input", () => { batchReasonDraft = reason.value; });
    label.htmlFor = reason.id;
    const actions = element("div", "live-actions");
    for (const [decision, verb] of [["approve", "Publish"], ["reject", "Reject"]]) {
      const button = element("button", decision === "approve" ? "primary-action" : "text-action", `${verb} ${batchLabel} verified`);
      button.type = "submit";
      button.value = decision;
      button.disabled = batchReviewing;
      actions.append(button);
    }
    const bySource = new Map();
    for (const item of pending) {
      const key = safeSource(item.source_url);
      if (!key) continue;
      if (!bySource.has(key)) bySource.set(key, []);
      bySource.get(key).push(item);
    }
    if (bySource.size > 1) {
      const hostCounts = new Map();
      for (const url of bySource.keys()) {
        const host = new URL(url).host;
        hostCounts.set(host, (hostCounts.get(host) || 0) + 1);
      }
      for (const [source, items] of bySource) {
        if (items.length < 2) continue;
        const group = items.slice(0, data.review_batch_limit);
        const count = group.length < items.length ? `first ${group.length} of ${items.length}` : group.length;
        const host = new URL(source).host;
        const label = hostCounts.get(host) === 1 ? host : source;
        const btn = element("button", "text-action", `Publish ${count} from ${label}`);
        btn.title = source;
        btn.type = "button";
        btn.disabled = batchReviewing;
        btn.addEventListener("click", () => {
          const text = reason.value.trim();
          if (text) reviewBatch(group, "approve", text);
          else reason.focus();
        });
        actions.append(btn);
      }
    }
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const text = reason.value.trim();
      if (text && event.submitter?.value) reviewBatch(batch, event.submitter.value, text);
      else reason.focus();
    });
    form.append(label, reason, actions);
    container.replaceChildren(form);
  }

  function renderReview(force = false) {
    const candidates = data?.review || [];
    const key = JSON.stringify([revision, batchReviewing, candidates]);
    if (!force && key === reviewKey) return;
    const firstReview = reviewKey === undefined;
    reviewKey = key;
    const pending = candidates.filter((candidate) => reviewStatus(candidate) === "pending");
    const other = candidates.filter((candidate) => reviewStatus(candidate) !== "pending");
    openReview.hidden = revision !== null || !pending.length;
    updateText(openReview, `Review ${pluralLabel(pending.length, "claim")}`);
    const batchContainer = ui["live-review-batch"];
    const batchFocused = batchContainer?.contains(document.activeElement) ? document.activeElement : null;
    const batchSelection = batchFocused && "selectionStart" in batchFocused
      ? [batchFocused.selectionStart, batchFocused.selectionEnd] : null;
    renderBatchBar(pending);
    if (batchFocused?.id) {
      const restored = document.getElementById(batchFocused.id);
      if (restored) {
        restored.focus({preventScroll: true});
        if (batchSelection && "setSelectionRange" in restored) {
          restored.setSelectionRange(batchSelection[0], batchSelection[1]);
        }
      }
    }
    const focused = reviewList.contains(document.activeElement) ? document.activeElement : null;
    const candidateId = focused?.closest("details[data-candidate]")?.dataset.candidate;
    const opened = new Set([...reviewList.querySelectorAll("details[open]")].map((item) => item.dataset.candidate));
    if (pending.length && (firstReview || !reviewList.querySelector('[data-review-status="pending"]'))) {
      opened.add(pending[0].id);
    }
    const items = pending.map((candidate) => candidateRow(candidate, opened.has(candidate.id)));
    if (other.length) {
      if (pending.length) {
        const wrapper = element("li", "live-list-item");
        const bucket = element("details");
        bucket.dataset.candidate = "other-reviewed-bucket";
        bucket.open = opened.has("other-reviewed-bucket");
        bucket.append(element("summary", "", `Other claims (${other.length} published, rejected, or unsupported)`));
        const sub = element("ul", "live-list");
        sub.append(...other.map((candidate) => candidateRow(candidate, opened.has(candidate.id))));
        bucket.append(sub);
        wrapper.append(bucket);
        items.push(wrapper);
      } else {
        items.push(...other.map((candidate) => candidateRow(candidate, opened.has(candidate.id))));
      }
    }
    reviewList.replaceChildren(...items);
    updateText(ui["live-review-status"], candidates.length
      ? (pending.length ? `${pluralLabel(pending.length, "claim")} ready for your review.` : "No claims awaiting a publication decision.")
      : (recordedRun ? "No claims available to review yet." : "Run a search to collect claims for review."));
    if (focused) {
      const current = [...reviewList.querySelectorAll("details")].find((item) => item.dataset.candidate === candidateId);
      (document.getElementById(focused.id) || current?.querySelector("summary"))?.focus({preventScroll: true});
    }
  }

  async function decideFollowUp(proposal, decision) {
    if (deciding.has(proposal.id)) return;
    deciding.add(proposal.id);
    if (!proposalRequests.has(proposal.id)) proposalRequests.set(proposal.id, crypto.randomUUID());
    renderQuestionsAndFollowUps(true);
    alertText(ui["live-follow-up-error"], "");
    try {
      const path = `follow-ups/${encodeURIComponent(proposal.id)}/${decision}`;
      const body = decision === "approve"
        ? {request_id: proposalRequests.get(proposal.id), reason: "Approved proposed follow-up from workspace"}
        : {reason: "Dismissed proposed follow-up from workspace"};
      await request(route(path), "POST", undefined, body);
      onChange();
    } catch (error) {
      alertText(ui["live-follow-up-error"], error.message);
    } finally {
      deciding.delete(proposal.id);
      renderQuestionsAndFollowUps(true);
    }
  }

  async function applyMergeSuggestion(suggestion) {
    const key = `${suggestion.source.id}:${suggestion.target.id}`;
    if (merging.has(key)) return;
    merging.add(key);
    renderQuestionsAndFollowUps(true);
    alertText(ui["live-review-error"], "");
    try {
      await request(route("merges"), "POST", undefined, {
        source_id: suggestion.source.id,
        target_id: suggestion.target.id,
        reason: suggestion.reason,
      });
      onChange();
    } catch (error) {
      alertText(ui["live-review-error"], error.message);
    } finally {
      merging.delete(key);
      renderQuestionsAndFollowUps(true);
    }
  }

  function renderQuestionsAndFollowUps(force = false) {
    const questions = data?.questions || [];
    const proposals = data?.follow_ups || [];
    const merges = data?.suggested_merges || [];
    const key = JSON.stringify([
      revision, recordedRun?.status || null, questions, proposals, merges,
      (data?.board?.findings || []).map((f) => [f.claim_revision_id, f.statement]),
      (data?.review || []).map((c) => [c.id, c.statement, c.status]),
      [...deciding], [...merging],
    ]);
    if (!force && key === questionsFollowUpsKey) return;
    questionsFollowUpsKey = key;
    const qSection = ui["live-questions-section"];
    const qList = ui["live-question-coverage"];
    if (qSection && qList) {
      qSection.hidden = !questions.length;
      qList.replaceChildren(...questions.map((item) => {
        const row = element("li", "live-list-item");
        row.append(
          element("strong", "", item.prompt),
          element("span", "live-review-state", humanLabel(item.status)),
          element("p", "live-note", item.reason),
        );
        if (item.queries?.length) row.append(element("p", "live-note", `Searches · ${item.queries.join(" · ")}`));
        for (const url of item.source_urls || []) {
          const source = safeSource(url);
          if (source) {
            const link = element("a", "live-source", new URL(source).hostname);
            link.href = source;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            row.append(link);
          }
        }
        const ids = new Set(item.finding_ids);
        for (const finding of (data.board?.findings || []).filter((f) => ids.has(f.claim_revision_id))) {
          const evidence = element("button", "text-action", finding.statement);
          evidence.type = "button";
          evidence.addEventListener("click", () => onEvidence(finding));
          row.append(evidence);
        }
        for (const id of item.pending_candidate_ids || []) {
          const candidate = (data.review || []).find((c) => c.id === id);
          if (!candidate) continue;
          const button = element("button", "text-action", `Review · ${candidate.statement}`);
          button.type = "button";
          button.addEventListener("click", () => {
            onReview();
            const detail = [...reviewList.querySelectorAll("details")].find((entry) => entry.dataset.candidate === id);
            if (detail) {
              detail.open = true;
              detail.querySelector("summary")?.focus();
            }
          });
          row.append(button);
        }
        return row;
      }));
    }
    const fSection = ui["live-follow-ups-section"];
    const fList = ui["live-follow-ups"];
    if (fSection && fList) {
      fSection.hidden = revision !== null || !proposals.length;
      fList.replaceChildren(...proposals.map((prop) => {
        const row = element("li", "live-list-item");
        const state = prop.decision ? (prop.decision === "approve" ? "Approved" : "Dismissed") : "Awaiting approval";
        row.append(
          element("strong", "", `${humanLabel(prop.kind)} · ${prop.plan?.target || prop.target}`),
          element("span", "live-review-state", state),
          element("p", "live-note", [prop.question_prompt, prop.rationale].filter(Boolean).join(" · ")),
        );
        if (prop.plan && !prop.decision) {
          const scope = prop.plan.scope;
          row.append(auditDetails([
            ["Source", prop.source_url], ["Date range", `${scope.date_from || "Any start"} – ${scope.date_to || "Any end"}`],
            ["Allowed domains", scope.domains.join(", ") || "Public web"], ["Excluded domains", scope.excluded_domains.join(", ") || "None"],
            ["Exclusions", scope.exclusions.join(", ") || "None"],
            ["Worker limit", prop.plan.workers], ["Provider-call limit", prop.plan.max_calls ?? "No limit"],
            ["HTTP request limit", prop.plan.max_network_requests],
            ["Providers", providerRoles.map((role) => `${humanLabel(role)} · ${prop.plan.roles[role]}`).join(", ")],
          ]));
        }
        if (prop.plan_error) row.append(element("p", "live-note", prop.plan_error));
        if (!prop.decision && !activeStatuses.has(recordedRun?.status)) {
          const actions = element("div", "live-actions");
          const approveBtn = element("button", "primary-action", "Approve & search");
          approveBtn.type = "button";
          approveBtn.disabled = !prop.plan || deciding.has(prop.id);
          approveBtn.addEventListener("click", () => decideFollowUp(prop, "approve"));
          const dismissBtn = element("button", "text-action", "Dismiss");
          dismissBtn.type = "button";
          dismissBtn.disabled = deciding.has(prop.id);
          dismissBtn.addEventListener("click", () => decideFollowUp(prop, "dismiss"));
          actions.append(approveBtn, dismissBtn);
          row.append(actions);
        }
        return row;
      }));
    }
    const mSection = ui["live-merges-section"];
    const mList = ui["live-suggested-merges"];
    if (mSection && mList) {
      mSection.hidden = revision !== null || !merges.length;
      mList.replaceChildren(...merges.map((suggestion) => {
        const row = element("li", "live-list-item");
        row.append(
          element("strong", "", `${suggestion.source.name} → ${suggestion.target.name}`),
          element("p", "live-note", suggestion.reason),
        );
        const btn = element("button", "text-action", "Merge entities");
        const mergeKey = `${suggestion.source.id}:${suggestion.target.id}`;
        btn.type = "button";
        btn.disabled = merging.has(mergeKey);
        btn.addEventListener("click", () => applyMergeSuggestion(suggestion));
        row.append(btn);
        return row;
      }));
    }
  }

  function render() {
    if (!data) return;
    const run = latest(data.runs || []);
    if (run && (!recordedRun || run.id !== recordedRun.id)) {
      starting = false;
      composed = false;
      showPreview(false);
    }
    recordedRun = run;
    const historic = revision !== null;
    const running = starting || activeStatuses.has(run?.status);
    form.hidden = historic || running || (!!run && !composed);
    followUp.hidden = historic || !run || running || composed;
    const scope = latest(data.scopes || []);
    const summary = ui["live-scope-summary"];
    const key = JSON.stringify([form.hidden, scope]);
    summary.hidden = !form.hidden || !scope?.scope;
    if (key !== summaryKey) {
      summaryKey = key;
      summary.replaceChildren(...(scope?.scope ? [scopeSummary(scope.scope, scope.roles)] : []));
    }
    if (!previewInput && !composed) updateText(ui["live-scope-context"], scope ? "Approved search plan" : "Review a draft plan, then approve it to start web search.");
    renderProgress(run);
    renderQuestionsAndFollowUps();
    renderReview();
    updateActions();
  }

  function update(value, cutoff = null) {
    const nextContext = value ? `${value.investigation.id}:${cutoff ?? "current"}` : null;
    const contextChanged = nextContext !== context;
    if (contextChanged) {
      context = nextContext;
      revision = cutoff;
      recordedRun = null;
      starting = false;
      composed = false;
      runRequest = undefined;
      progressKey = undefined;
      reviewKey = undefined;
      questionsFollowUpsKey = undefined;
      reviewDrafts.clear();
      batchReasonDraft = "";
      batchReviewing = false;
      proposalRequests.clear();
      deciding.clear();
      merging.clear();
      alertText(ui["live-action-error"], "");
      alertText(ui["live-run-error"], "");
      alertText(ui["live-review-error"], "");
      question.value = value?.investigation.question || "";
      keywords.value = (value?.investigation.keywords || []).join(", ");
      ui["live-provider-options"].open = false;
      showPreview(false);
    }
    data = value;
    const heldRuns = cutoff === null ? (value?.runs || []).filter(run => run.restore_approval_required) : [];
    showRestoreReview(nextContext, heldRuns);
    if (!data) {
      form.hidden = true;
      followUp.hidden = true;
      openReview.hidden = true;
      reviewList.replaceChildren();
      updateText(ui["live-review-status"], "Investigation unavailable.");
      renderProgress(null);
      return;
    }
    if (config && contextChanged) renderProviders(latest(data.scopes || [])?.roles);
    else if (!configError) loadConfig();
    render();
  }

  previewButton.addEventListener("click", previewScope);
  editQuestion.addEventListener("click", () => {
    showPreview(false);
    alertText(ui["live-action-error"], "");
    updateText(ui["live-scope-context"], "Edit your question, then review the revised plan.");
    updateActions();
    question.focus();
  });
  form.addEventListener("submit", startRun);
  question.addEventListener("input", invalidatePreview);
  keywords.addEventListener("input", invalidatePreview);
  for (const role of providerRoles) ui[`live-${role}`].addEventListener("change", () => {
    if (role === "planning") invalidatePreview();
    renderProviderStatus();
  });
  followUp.addEventListener("click", () => {
    composed = true;
    question.value = "";
    keywords.value = "";
    updateText(ui["live-scope-context"], "Review a plan for the follow-up question before starting web search.");
    render();
    question.focus();
  });
  cancel.addEventListener("click", cancelRun);
  openReview.addEventListener("click", onReview);
  return {update, showEngineering, previewScope, reloadProviders};
}
