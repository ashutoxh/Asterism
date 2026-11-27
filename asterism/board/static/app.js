import {relationshipStyle, relationshipStyles, renderGraph} from "/graph.js";
import {createEngineering} from "/engineering.js";
import {createInvestigations, takeSearchPlanRequest} from "/investigations.js";
import {createPathExplorer} from "/paths.js";
import {createLiveResearch} from "/live.js";
import {createProviderSettings} from "/settings.js";
import {workspaceFetch} from "/workspace-session.js";

const ui = Object.fromEntries([...document.querySelectorAll("[id]")].map((node) => [node.id, node]));
const tabs = ["map", "findings", "research", "review", "report", "history", "engineering"];
const narrowLayout = matchMedia("(max-width: 42rem)");
const requestedProject = new URL(location.href).searchParams.get("project");
let projectId = requestedProject;
let liveMode = true;
let liveWorkspace = null;
const engineering = createEngineering(ui, request);
const investigations = createInvestigations(ui, request, requestedProject, openSavedWorkspace);
const liveResearch = createLiveResearch(ui, request, livePath, () => refreshFromEvents(0),
  () => selectTab("review", true), (finding) => openEvidence(finding));
createProviderSettings(ui, request, () => liveResearch.reloadProviders());

const state = {
  workspace: null,
  tab: "map",
  selection: null,
  pending: null,
  revision: null,
  report: null,
  history: null,
  scopeOpen: null,
  noInvestigation: false,
  path: null,
};

const pathExplorer = createPathExplorer(ui["path-explorer"], claimButton, (claimIds) => {
  state.path = claimIds;
  drawMap();
  updateSelection();
});
let findingsKey = "";

const eventLabels = {
  proposed: "Proposed",
  pledged: "Pledged",
  authorized: "Authorized",
  appropriated: "Appropriated",
  obligated: "Obligated",
  committed: "Committed",
  completed: "Completed",
  disbursed: "Disbursed",
  delivered: "Delivered",
  disclosed: "Disclosed",
  reported: "Reported",
  cancelled: "Cancelled",
  undisclosed: "Undisclosed",
};

const amountLabels = {
  upper_bound: "Upper bound",
  lower_bound: "Lower bound",
  range: "Range",
  estimate: "Estimate",
  exact: "Exact amount",
  undisclosed: "Undisclosed",
};

const spanRoleLabels = {
  primary: "Exact source passage",
  entity: "Entity context",
  period: "Period / year",
  units: "Units",
  qualification: "Qualification / footnote",
};

const attributionLabels = {
  studio_announcement: "Studio announcement",
};

const reviewLabels = {
  local_text_v1: "Local announcement review",
  prerecorded_fixture_v1: "Prerecorded fixture review",
};

const displayDate = new Intl.DateTimeFormat("en", {
  dateStyle: "medium",
  timeZone: "UTC",
});

const displayTimestamp = new Intl.DateTimeFormat("en", {
  dateStyle: "medium",
  timeStyle: "short",
  timeZone: "UTC",
});

const revisionTimestamp = new Intl.DateTimeFormat("en", {
  dateStyle: "medium",
  timeStyle: "medium",
  timeZone: "UTC",
});

function dateText(value, formatter = displayDate) {
  const date = new Date(value);
  return value && !Number.isNaN(date.getTime()) ? formatter.format(date) : "";
}

function labelText(value) {
  return value?.replaceAll("_", " ").replace(/^./, (letter) => letter.toLocaleUpperCase()) || "";
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function put(id, text) {
  ui[id].textContent = text;
  ui[id].hidden = !text;
}

function countLabel(count, singular, plural = `${singular}s`) {
  return `${count} ${count === 1 ? singular : plural}`;
}

function revisionLabel(revision) {
  const date = dateText(revision.known_at, revisionTimestamp);
  return liveMode ? `${date} UTC` : `${date} UTC · Scope ${revision.scope_version}`;
}

function livePath(resource, options = {}) {
  return revisionPath(`/api/live/${encodeURIComponent(projectId)}/${resource}`, options);
}

function revisionPath(path, options = {}) {
  const query = new URLSearchParams(options);
  if (state.revision) query.set("revision", state.revision.id);
  const text = query.toString();
  return text ? `${path}?${text}` : path;
}

function projectPath(path) {
  if (!projectId || path.startsWith("/api/investigations") || path.startsWith("/api/live/")) return path;
  const url = new URL(path, location.origin);
  url.searchParams.set("project", projectId);
  return url.pathname + url.search;
}

async function request(path, method = "GET", signal, body = {}) {
  const options = {method, signal, headers: {Accept: "application/json"}};
  if (method === "POST" || method === "PUT") {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await workspaceFetch(projectPath(path), options);
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = Array.isArray(result.detail) ? result.detail.map(({msg}) => msg).join(" · ") : result.detail;
    const error = new Error(result.error || detail || "The workspace request failed.");
    error.status = response.status;
    throw error;
  }
  return result;
}

function renderScope() {
  const needsRun = Boolean(state.workspace && !state.workspace.run && !state.revision);
  const open = !narrowLayout.matches || (state.scopeOpen ?? (needsRun || !ui["workspace-error"].hidden));
  ui["workspace-grid"].classList.toggle("awaiting-run", needsRun);
  ui["workspace-grid"].classList.toggle("scope-open", open);
  ui["toggle-scope"].setAttribute("aria-expanded", String(open));

  const scope = ui["scope-panel"];
  const board = ui["board-panel"];
  const scopeFirst = !narrowLayout.matches || needsRun;
  if ((scope.nextElementSibling === board) !== scopeFirst) {
    const focused = scope.contains(document.activeElement) ? document.activeElement : null;
    board.insertAdjacentElement(scopeFirst ? "beforebegin" : "afterend", scope);
    if (focused?.getClientRects().length) focused.focus({preventScroll: true});
  }
}

function renderWorkspace() {
  const {workspace, pending, revision} = state;
  const question = workspace?.question;
  const run = workspace?.run;
  const overview = workspace?.overview;

  const projectTitle = workspace?.project?.title;
  ui["project-title"].textContent = projectTitle || "Research workspace";
  put("investigation-context", workspace ? liveMode ? "Live web investigation" : "Synthetic financing investigation" : "");
  document.title = projectTitle ? `${projectTitle} · Asterism` : "Asterism";
  ui["revision-bar"].hidden = !workspace && !revision;
  ui["revision-bar"].classList.toggle("is-historical", Boolean(revision));
  put("revision-context", revision ? `Historical revision · ${revisionLabel(revision)}` : "Current investigation");
  ui["return-current"].hidden = !revision;
  ui["return-current"].disabled = Boolean(pending);

  if (question) {
    ui["scope-state"].textContent = question.approved ? "Approved" : "Awaiting approval";
  } else {
    ui["scope-state"].textContent = pending ? "Loading scope…" : "Scope unavailable";
  }
  ui["scope-state"].classList.toggle("approved", Boolean(question?.approved));
  put("scope-question", question?.text || "");
  ui.approve.hidden = liveMode || Boolean(revision) || !question || question.approved;
  ui.approve.disabled = Boolean(pending);
  ui.approve.textContent = pending === "approve" ? "Approving…" : "Approve scope";

  if (run) {
    const status = run.restore_approval_required ? "Paused for your approval" : liveMode ? labelText(run.status) : "Completed";
    ui["run-state"].textContent = [status, run.worker_count && countLabel(run.worker_count, "worker")].filter(Boolean).join(" · ");
  } else if (pending === "run") {
    ui["run-state"].textContent = "Running local investigation…";
  } else if (question) {
    ui["run-state"].textContent = question.approved ? "Ready to run" : "Waiting for scope approval";
  } else {
    ui["run-state"].textContent = pending ? "Checking status…" : "Run status unavailable";
  }

  put("run-detail", overview
    ? `${countLabel(overview.published_count, "published finding")} · ${overview.rejected_count} rejected · ${overview.held_count} held`
    : "");
  ui.run.hidden = liveMode || Boolean(revision) || !question?.approved || Boolean(run);
  ui.run.disabled = Boolean(pending);
  ui.run.textContent = pending === "run" ? "Running…" : "Run local investigation";
  ui["tab-research"].hidden = !liveMode || !workspace || Boolean(revision);
  ui["tab-review"].hidden = !liveMode || !workspace || Boolean(revision);
  ui["tab-engineering"].hidden = liveMode && Boolean(revision);
  ui["fixture-engineering"].hidden = liveMode;
  ui["live-engineering"].hidden = !liveMode;
  ui.search.placeholder = liveMode ? "Search published findings…" : "Search names, amounts, dates…";
  ui["finding-state-heading"].textContent = liveMode ? "Relationship" : "State";
  if (liveMode) liveResearch.update(liveWorkspace, revision?.id ?? null);
  const families = new Set((workspace?.findings || []).map((finding) => relationshipStyle(finding).family));
  for (const key of ui["map-legend"].querySelectorAll("[data-family]")) key.hidden = !families.has(key.dataset.family);
  updateRelationshipFilter();
  renderScope();
  renderViews();
}

function normalizeSearch(value) {
  return value.normalize("NFKD").toLocaleLowerCase().replace(/\p{M}/gu, "");
}

function searchTerms(finding) {
  return [
    finding.subject.name, finding.work.name, finding.statement,
    ...(finding.subject.aliases || []), ...(finding.work.aliases || []),
    relationshipStyle(finding).label, eventLabels[finding.event_state] || labelText(finding.event_state),
    amountLabels[finding.amount_kind], attributionLabels[finding.attribution],
    finding.money_original, finding.amount, finding.currency,
    finding.period, finding.unit_label, finding.qualification,
    finding.event_on, dateText(finding.event_on), Object.hasOwn(relationshipStyles, finding.predicate) && "financing",
    ...((finding.qualifiers || []).flatMap(({name, value}) => [name, value])),
    ...((finding.spans || []).map(({quotation}) => quotation)),
  ].filter(Boolean).join(" ");
}

function visibleFindings(findings = state.workspace?.findings || []) {
  const tokens = normalizeSearch(ui.search.value.trim()).split(/\s+/u).filter(Boolean);
  const predicate = ui["relationship-filter"].value;
  return findings.filter((finding) => {
    if (predicate && finding.predicate !== predicate) return false;
    const terms = normalizeSearch(searchTerms(finding));
    return tokens.every((token) => terms.includes(token));
  });
}

function emptyMessage() {
  if (state.noInvestigation) return "Choose a saved investigation or start a new one.";
  if (!state.workspace) return state.pending ? "Loading investigation…" : "Investigation unavailable.";
  if (state.workspace.findings.length) {
    if (ui["relationship-filter"].value) return "No findings match these filters.";
    if (ui.search.value.trim()) return "No findings match your search.";
  }
  if (state.revision) return "No published findings are available for this revision.";
  if (liveMode) return state.workspace.run
    ? "Published findings appear here after evidence review."
    : "Review a search plan in Research to get started.";
  if (!state.workspace.question.approved) return "Approve the scope to begin the investigation.";
  if (state.pending === "run") return "Checking the local evidence…";
  if (!state.workspace.run) return "Run the investigation to check the local evidence.";
  return "No published findings are available.";
}

function drawMap(findings = visibleFindings()) {
  renderGraph(ui.graph, state.workspace?.findings || [], findings, claimButton, state.path);
}

function renderFindingRows(findings) {
  // Claim revisions are immutable, so a reconnect can retain focused rows with the same IDs.
  const key = findings.map((finding) => finding.claim_revision_id).join("|");
  if (key !== findingsKey) {
    findingsKey = key;
    ui["findings-body"].replaceChildren(...findings.map(findingRow));
  }
  ui["findings-table"].hidden = findings.length === 0;
}

function renderViews() {
  const findings = visibleFindings();
  const lostSelection = state.selection && !findings.some((finding) => finding.claim_revision_id === state.selection.id);
  const returnFocus = lostSelection && ui.evidence.contains(document.activeElement);
  renderSearchControls();
  renderResultCount();
  ui["map-view"].setAttribute("aria-busy", String(Boolean(state.pending)));
  ui["findings-view"].setAttribute("aria-busy", String(Boolean(state.pending)));
  pathExplorer.update(findings);
  drawMap(findings);
  renderFindingRows(findings);
  put("map-empty", findings.length ? "" : emptyMessage());
  put("findings-empty", findings.length ? "" : emptyMessage());
  renderReport();
  renderHistory();
  updateEngineering(findings);
  if (lostSelection) closeEvidence(returnFocus);
  updateSelection();
}

function renderSearchControls() {
  const offBoard = ["history", "research", "review", ...(liveMode ? ["engineering"] : [])].includes(state.tab);
  const unavailable = offBoard || !state.workspace;
  ui["search-toolbar"].hidden = liveMode && offBoard;
  ui.search.disabled = unavailable;
  ui["relationship-filter"].disabled = unavailable;
  ui["clear-search"].hidden = unavailable || !ui.search.value;
  ui["search-shortcut"].hidden = unavailable || Boolean(ui.search.value);
}

function updateRelationshipFilter() {
  const select = ui["relationship-filter"];
  const options = [...new Map((state.workspace?.findings || []).map((finding) => [
    finding.predicate, relationshipStyle(finding).label,
  ]))].sort(([, left], [, right]) => left.localeCompare(right));
  const expected = [["", "All connections"], ...options];
  if (JSON.stringify(expected) === JSON.stringify([...select.options].map(({value, text}) => [value, text]))) return;
  const previous = select.value;
  select.replaceChildren(...expected.map(([value, name]) => new Option(name, value)));
  select.value = expected.some(([value]) => value === previous) ? previous : "";
}

function renderResultCount() {
  const data = state.tab === "report" ? state.report?.data : state.workspace;
  put("result-count", data && !ui.search.disabled
    ? `${visibleFindings(data.findings).length} of ${countLabel(data.findings.length, "finding")}`
    : "");
}

function claimButton(finding, className) {
  const button = element("button", className);
  button.type = "button";
  button.dataset.finding = finding.claim_revision_id;
  button.setAttribute("aria-controls", "evidence");
  button.setAttribute("aria-pressed", "false");
  button.addEventListener("click", () => openEvidence(finding));
  return button;
}

function findingRow(finding) {
  const row = element("tr");
  row.setAttribute("role", "row");
  const label = element("td");
  const button = claimButton(finding, "finding-link");
  button.textContent = finding.statement;
  label.append(button);
  const date = element("td");
  date.dataset.label = "Event date";
  if (finding.event_on) {
    const time = element("time", "", finding.event_on);
    time.dateTime = finding.event_on;
    date.append(time);
  } else if (finding.period) {
    date.textContent = finding.period;
  }
  const status = element("td");
  status.dataset.label = liveMode ? "Relationship" : "State";
  const style = relationshipStyle(finding);
  const badge = element("span", "state-label", liveMode ? style.label : eventLabels[finding.event_state] || labelText(finding.event_state));
  badge.dataset.family = style.family;
  status.append(badge);
  for (const cell of [label, status, date]) cell.setAttribute("role", "cell");
  row.append(label, status, date);
  return row;
}

function reportFinding(finding) {
  const item = element("li", "document-item");
  const date = dateText(finding.event_on);
  const statement = element("h3", "", finding.statement);
  const label = liveMode ? relationshipStyle(finding).label : eventLabels[finding.event_state] || labelText(finding.event_state);
  const qualifiers = element("p", "", [label, date].filter(Boolean).join(" · "));
  const evidence = claimButton(finding, "text-action report-focus");
  evidence.textContent = "View evidence";
  evidence.setAttribute("aria-label", `View evidence for ${finding.statement}`);
  item.append(statement, qualifiers);
  const sourceDate = dateText(finding.citation?.source_published_on);
  if (sourceDate) item.append(element("p", "", `Source published ${sourceDate}`));
  item.append(evidence);
  return item;
}

function renderReport() {
  const report = state.report;
  const findings = visibleFindings(report?.data?.findings || []);
  ui["report-downloads"].hidden = !report?.data;
  ui["report-findings"].replaceChildren(...findings.map(reportFinding));
  ui["report-findings"].hidden = !findings.length;
  ui["report-view"].setAttribute("aria-busy", String(Boolean(report?.loading)));
  const empty = report?.data && !findings.length ? emptyMessage() : "";
  put("report-empty", report?.error || (report?.data ? empty : "Loading report…"));
}

for (const format of ["json", "csv", "md"]) {
  const button = ui[`download-${format}`];
  button.addEventListener("click", async () => {
    const path = liveMode ? livePath("report", {format: format === "md" ? "markdown" : format})
      : projectPath(revisionPath("/api/export", {format}));
    button.disabled = true;
    try {
      const response = await workspaceFetch(path);
      if (!response.ok) throw new Error();
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `asterism-report.${format}`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      put("report-empty", "The report could not be downloaded. Please try again.");
    } finally {
      button.disabled = false;
    }
  });
}

function historyItem(revision) {
  const item = element("li", "document-item");
  const name = revision.title || (revision.kind === "correction" ? "Source correction" : "Investigation run");
  const selected = state.revision?.id === revision.id;
  const date = revisionLabel(revision);
  const dateLabel = element("time", "", date);
  dateLabel.dateTime = revision.known_at;
  const when = element("p");
  when.append(dateLabel);
  const button = element("button", "text-action", selected ? "Open selected revision" : "Open revision");
  button.type = "button";
  button.disabled = Boolean(state.pending);
  button.dataset.revision = revision.id;
  button.setAttribute("aria-label", `Open revision for ${name.toLowerCase()} · ${date}`);
  if (selected) button.setAttribute("aria-current", "true");
  button.addEventListener("click", () => chooseRevision(revision));
  item.append(element("h3", "", name), when, button);
  return item;
}

function renderHistory() {
  const history = state.history;
  const rows = history?.data?.revisions || [];
  ui["history-revisions"].replaceChildren(...rows.map(historyItem));
  ui["history-revisions"].hidden = !rows.length;
  ui["history-view"].setAttribute("aria-busy", String(Boolean(history?.loading)));
  put("history-empty", history?.error || (history?.data
    ? (rows.length ? "" : "No investigation revisions are available.")
    : "Loading history…"));
}

function clearDocumentData(tab) {
  state[tab]?.controller.abort();
  state[tab] = null;
}

async function loadActiveDocument() {
  const tab = state.tab;
  if (state.pending || !state.workspace || (tab !== "report" && tab !== "history") || state[tab]?.loading || state[tab]?.data) return;
  const panel = {loading: true, controller: new AbortController()};
  state[tab] = panel;
  const render = tab === "report" ? renderReport : renderHistory;
  render();
  try {
    if (liveMode && tab === "history") {
      panel.data = {revisions: (liveWorkspace?.revisions || []).map((revision) => ({
        id: String(revision.revision), title: revision.title, known_at: revision.recorded_at,
      }))};
    } else {
      const path = liveMode ? livePath("report") : tab === "report" ? revisionPath("/api/report") : "/api/history";
      panel.data = await request(path, "GET", panel.controller.signal);
    }
  } catch {
    panel.error = `The ${tab} is unavailable. Select its tab to try again.`;
  } finally {
    panel.loading = false;
    if (state[tab] === panel) {
      render();
      renderResultCount();
      updateSelection();
    }
  }
}

function chooseRevision(revision) {
  if (state.pending) return;
  state.revision = revision;
  loadWorkspace("load");
  if (["history", "research", "review"].includes(state.tab) || ui[`tab-${state.tab}`].hidden) selectTab("map");
  const destination = ui["revision-bar"].hidden ? ui[`tab-${state.tab}`] : ui["revision-context"];
  destination.focus({preventScroll: true});
}

function selectTab(tab, moveFocus = false) {
  state.tab = tab;
  if (tab === "engineering" && state.selection) closeEvidence(false);
  for (const name of tabs) {
    const active = tab === name;
    const button = ui[`tab-${name}`];
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    ui[`${name}-view`].hidden = !active;
    if (active && moveFocus) button.focus();
  }
  ui["map-legend"].hidden = tab !== "map";
  renderSearchControls();
  renderResultCount();
  loadActiveDocument();
  updateEngineering();
}

function updateEngineering(findings = visibleFindings()) {
  if (liveMode) {
    liveResearch.showEngineering(state.tab === "engineering");
    return;
  }
  engineering.update({
    active: state.tab === "engineering",
    revisionId: state.revision?.id ?? null,
    findings: state.workspace ? findings : null,
  });
}

function openEngineeringTrace(finding) {
  selectTab("engineering", true);
  engineering.selectClaim(finding.claim_revision_id);
}

function updateSelection() {
  for (const button of document.querySelectorAll("button[data-finding]")) {
    button.setAttribute("aria-pressed", String(button.dataset.finding === state.selection?.id));
  }
}

function syncEvidenceMode() {
  const modal = Boolean(state.selection) && narrowLayout.matches;
  if (modal) {
    ui.evidence.setAttribute("role", "dialog");
    ui.evidence.setAttribute("aria-modal", "true");
  } else {
    ui.evidence.removeAttribute("role");
    ui.evidence.removeAttribute("aria-modal");
  }
  for (const id of ["skip-link", "topbar", "investigation-sidebar", "workspace-header", "revision-bar", "scope-panel", "board-panel"]) {
    ui[id].inert = modal;
  }
  document.body.classList.toggle("evidence-modal-open", modal);
  if (modal && !ui.evidence.contains(document.activeElement)) ui["evidence-heading"].focus();
}

function setEvidenceOpen(open) {
  ui.evidence.hidden = !open;
  ui.evidence.classList.toggle("is-open", open);
  ui["workspace-grid"].classList.toggle("evidence-open", open);
  syncEvidenceMode();
}

function closeEvidence(restoreFocus = true) {
  const previous = state.selection;
  state.selection = null;
  previous?.controller.abort();
  setEvidenceOpen(false);
  ui["close-evidence"].hidden = true;
  ui["evidence-content"].replaceChildren();
  updateSelection();
  if (restoreFocus && previous) {
    const trigger = [...ui[`${state.tab}-view`].querySelectorAll("button[data-finding]")]
      .find((button) => button.dataset.finding === previous.id);
    const returnToSearch = previous.fromSearch && !ui.search.disabled;
    (returnToSearch ? ui.search : (trigger || ui[`tab-${state.tab}`])).focus();
  }
}

function detailList(rows) {
  const list = element("dl", "source-details");
  for (const [label, value, code] of rows) {
    if (!value) continue;
    const detail = element("div");
    const description = element("dd");
    description.append(code ? element("code", "", value) : document.createTextNode(value));
    detail.append(element("dt", "", label), description);
    list.append(detail);
  }
  return list;
}

function showEvidence(finding, evidence) {
  const title = element("h3", "", finding.statement);
  const financial = evidence.financial || finding.financial;
  const eventState = evidence.event_state || finding.event_state;
  const amountKind = evidence.amount_kind || finding.amount_kind;
  const context = element("p", "evidence-context", [
    eventLabels[eventState] || labelText(eventState), amountLabels[amountKind],
    financial?.period || finding.period,
    financial?.unit_label || finding.unit_label,
    attributionLabels[finding.attribution] || (liveMode ? finding.attribution : ""),
  ].filter(Boolean).join(" · "));
  const excerpt = element("div", "excerpt");
  const spans = Array.isArray(evidence.spans) ? evidence.spans : [];
  const supporting = spans.filter((span) => span.role !== "primary");
  excerpt.append(
    element("h3", "", supporting.length ? "Primary passage" : "Exact source excerpt"),
    element("blockquote", "", evidence.quotation ?? evidence.excerpt),
  );
  if (supporting.length) {
    const list = element("div", "evidence-spans");
    for (const span of supporting) {
      const card = element("section", "evidence-span");
      card.dataset.role = span.role;
      const heading = element("header", "evidence-span-header");
      heading.append(
        element("h4", "evidence-span-role", spanRoleLabels[span.role] || labelText(span.role)),
        element("span", "evidence-span-offsets", `Offsets ${span.start_offset}–${span.end_offset}`),
      );
      card.append(heading, element("blockquote", "", span.quotation));
      list.append(card);
    }
    excerpt.append(list);
  }
  const locator = evidence.locator || evidence.source_url;
  const originText = evidence.underlying_origin
    ? `${evidence.underlying_origin} (${countLabel(evidence.independent_origin_count, "documented origin")} · ${countLabel(evidence.origin_report_count, "report")})`
    : "";
  const conflictCount = (evidence.conflict_claim_revision_ids || finding.conflict_claim_revision_ids || []).length;
  const details = detailList([
    ["Historical revision", state.revision ? revisionLabel(state.revision) : ""],
    ["Record type", labelText(financial?.record_type || finding.record_type)],
    ["Owner / recipient", financial?.owner_or_recipient || finding.owner_or_recipient],
    ["Period", financial?.period || finding.period],
    ["Period basis", labelText(financial?.period_basis || finding.period_basis)],
    ["Amount (source wording)", financial?.amount_original || finding.money_original],
    ["Units", financial?.unit_label || finding.unit_label],
    ["Valuation basis", financial?.valuation_basis || finding.valuation_basis],
    ["Qualification", financial?.qualification || finding.qualification],
    ["Documented origin", originText],
    ["Comparable conflicts", conflictCount ? `${countLabel(conflictCount, "conflicting finding")} on this board` : ""],
    ["Event date", dateText(finding.event_on)],
    ["Source title", evidence.title],
    ["Source published", dateText(evidence.source_published_on || evidence.published_on)],
    ["Source locator", locator, true],
  ]);
  const metadata = element("details", "evidence-metadata");
  metadata.append(
    element("summary", "", "Capture and review details"),
    detailList([
      ["Captured (UTC)", dateText(evidence.captured_at, displayTimestamp)],
      ["Reviewed (UTC)", dateText(evidence.reviewed_at || evidence.review?.recorded_at, displayTimestamp)],
      ["Review basis", reviewLabels[evidence.review_basis] || evidence.review_basis],
      ["Review reason", evidence.review?.reason],
      ["Snapshot ID", evidence.snapshot_id, true],
      ["SHA-256", evidence.sha256, true],
      ["Character offsets", Number.isInteger(evidence.start_offset) && Number.isInteger(evidence.end_offset)
        ? `${evidence.start_offset}–${evidence.end_offset}` : ""],
    ]),
  );
  const content = ui["evidence-content"];
  content.replaceChildren(title, context, excerpt, details);
  if (liveMode && /^https?:\/\//i.test(locator)) {
    const link = element("a", "text-action", "Open original source");
    link.href = locator;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    content.append(link);
  }
  content.append(metadata);
  if (!liveMode) {
    const trace = element("button", "text-action evidence-trace-link", "Trace claim");
    trace.type = "button";
    trace.addEventListener("click", () => openEngineeringTrace(finding));
    content.append(trace);
  }
}

async function openEvidence(finding, moveFocus = true) {
  const id = finding.claim_revision_id;
  const fromSearch = moveFocus ? document.activeElement === ui.search : state.selection?.fromSearch;
  state.selection?.controller.abort();
  const selection = {id, fromSearch, controller: new AbortController()};
  state.selection = selection;
  ui.evidence.dataset.family = relationshipStyle(finding).family;
  setEvidenceOpen(true);
  ui["close-evidence"].hidden = false;
  ui["evidence-content"].replaceChildren(element("p", "evidence-placeholder", "Loading source excerpt…"));
  updateSelection();
  if (moveFocus) ui["evidence-heading"].focus();

  try {
    const path = liveMode ? livePath(`evidence/${encodeURIComponent(id)}`)
      : finding.evidence_url || revisionPath(`/api/evidence/${encodeURIComponent(id)}`);
    const evidence = await request(path, "GET", selection.controller.signal);
    if (state.selection === selection) showEvidence(finding, evidence);
  } catch (error) {
    if (state.selection !== selection) return;
    if (error.status === 404) {
      const refresh = loadWorkspace("load");
      ui[`tab-${state.tab}`].focus({preventScroll: true});
      await refresh;
      if (state.workspace) {
        ui["workspace-error-message"].textContent = "This finding is no longer available.";
        ui["workspace-error"].hidden = false;
        state.scopeOpen = true;
        renderScope();
      }
      return;
    }
    ui["evidence-content"].replaceChildren(
      element("p", "", "The evidence is unavailable. Reload this investigation view to check access."),
    );
    const reload = element("button", "text-action", "Reload workspace");
    reload.type = "button";
    reload.addEventListener("click", () => loadWorkspace("load"));
    ui["evidence-content"].append(reload);
  }
}

async function readWorkspace(action = "load") {
  if (liveMode) {
    const payload = await request(livePath("workspace"));
    return {workspace: payload.board, payload};
  }
  const path = action === "load" ? revisionPath("/api/workspace") : `/api/${action}`;
  return {workspace: await request(path, action === "load" ? "GET" : "POST"), payload: null};
}

function applyWorkspace(result) {
  state.workspace = result?.workspace || null;
  liveWorkspace = result?.payload || null;
}

async function loadWorkspace(action) {
  if (state.pending || (state.revision && action !== "load")) return;
  state.pending = action;
  ui["workspace-error"].hidden = true;
  clearDocumentData("report");
  clearDocumentData("history");
  if (action === "load") {
    applyWorkspace(null);
    closeEvidence(false);
    pathExplorer.reset();
  }
  renderWorkspace();

  try {
    applyWorkspace(await readWorkspace(action));
  } catch (error) {
    ui["workspace-error"].hidden = false;
    ui["workspace-error-message"].textContent = error.message;
    ui.retry.hidden = action !== "load";
  } finally {
    state.pending = null;
    renderWorkspace();
    loadActiveDocument();
  }
  if (action === "approve") (ui.approve.hidden ? ui.run : ui.approve).focus();
  if (action === "run") {
    state.scopeOpen = ui.run.hidden ? null : true;
    renderScope();
    (ui.run.hidden ? ui[`tab-${state.tab}`] : ui.run).focus();
  }
}

let eventRefresh;
let workspaceChanged = false;

function recheckSelection() {
  const previous = state.selection;
  if (!previous) return null;
  previous.controller.abort();
  const selection = {...previous, controller: new AbortController()};
  state.selection = selection;
  if (ui["evidence-content"].contains(document.activeElement)) ui["evidence-heading"].focus();
  ui["evidence-content"].replaceChildren(element("p", "evidence-placeholder", "Checking source access…"));
  return selection;
}

function restoreViewFocus(previous) {
  const {finding, revision} = previous?.dataset || {};
  if ((!finding && !revision) || previous.isConnected || document.activeElement !== document.body) return;
  const panel = ui[`${state.tab}-view`];
  const trigger = [...panel.querySelectorAll("button")].find((button) => (
    finding ? button.dataset.finding === finding : button.dataset.revision === revision
  ));
  (trigger || ui[`tab-${state.tab}`]).focus({preventScroll: true});
}

function refreshFromEvents(delay = 120) {
  workspaceChanged = true;
  if (eventRefresh !== undefined) return;
  eventRefresh = setTimeout(async () => {
    if (state.pending) {
      eventRefresh = undefined;
      refreshFromEvents();
      return;
    }
    workspaceChanged = false;
    let retryDelay = 120;
    const revision = state.revision;
    const focused = document.activeElement;
    const selection = recheckSelection();
    clearDocumentData("report");
    clearDocumentData("history");
    renderReport();
    renderHistory();
    try {
      const workspace = await readWorkspace();
      if (state.pending || revision !== state.revision) {
        workspaceChanged = true;
        return;
      }
      applyWorkspace(workspace);
      renderWorkspace();
      if (selection && state.selection === selection) {
        const finding = visibleFindings().find((row) => row.claim_revision_id === selection.id);
        if (finding) openEvidence(finding, false);
      }
      await loadActiveDocument();
      if (revision === state.revision) restoreViewFocus(focused);
    } catch (error) {
      if (state.pending || revision !== state.revision) return;
      applyWorkspace(null);
      closeEvidence(false);
      renderWorkspace();
      restoreViewFocus(focused);
      if (error.status === 401) {
        stopWorkspaceEvents?.();
        return;
      }
      if (!error.status || error.status >= 500) {
        workspaceChanged = true;
        retryDelay = 1000;
      }
    } finally {
      eventRefresh = undefined;
      if (workspaceChanged) refreshFromEvents(retryDelay);
    }
  }, delay);
}

for (const tab of tabs) {
  const button = ui[`tab-${tab}`];
  button.addEventListener("click", () => selectTab(tab));
  button.addEventListener("keydown", (event) => {
    const available = tabs.filter((name) => !ui[`tab-${name}`].hidden);
    const index = available.indexOf(tab);
    const target = {
      ArrowLeft: available[(index + available.length - 1) % available.length],
      ArrowRight: available[(index + 1) % available.length],
      Home: available[0],
      End: available.at(-1),
    }[event.key];
    if (target) {
      event.preventDefault();
      selectTab(target, true);
    }
  });
}

function clearSearch() {
  ui.search.value = "";
  ui.search.focus();
  renderViews();
}

ui.search.addEventListener("input", renderViews);
ui.search.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  const findings = visibleFindings();
  if (findings.length === 1) {
    if (state.tab === "engineering") engineering.selectClaim(findings[0].claim_revision_id);
    else openEvidence(findings[0]);
  }
});
ui["clear-search"].addEventListener("click", clearSearch);
ui["relationship-filter"].addEventListener("change", renderViews);
ui["toggle-scope"].addEventListener("click", () => {
  state.scopeOpen = ui["toggle-scope"].getAttribute("aria-expanded") !== "true";
  renderScope();
});
ui.approve.addEventListener("click", () => loadWorkspace("approve"));
ui.run.addEventListener("click", () => loadWorkspace("run"));
ui.retry.addEventListener("click", () => loadWorkspace("load"));
ui["return-current"].addEventListener("click", () => chooseRevision(null));
ui["close-evidence"].addEventListener("click", () => closeEvidence());
document.addEventListener("keydown", (event) => {
  if (ui["provider-settings-dialog"].open || ui["workspace-locked"].open) return;
  if (event.key === "Escape" && state.selection) {
    event.preventDefault();
    closeEvidence();
    return;
  }
  const editable = event.target instanceof Element && event.target.closest("input, textarea, select, [contenteditable]");
  if (event.key === "/" && !editable && !ui.search.disabled &&
      !event.altKey && !event.metaKey && !event.ctrlKey && !ui["workspace-header"].inert) {
    event.preventDefault();
    ui.search.focus();
  }
});
ui.evidence.addEventListener("keydown", (event) => {
  if (event.key !== "Tab" || !narrowLayout.matches) return;
  const controls = [...ui.evidence.querySelectorAll("button, summary, a[href]")]
    .filter((control) => !control.disabled && control.getClientRects().length);
  const index = controls.indexOf(document.activeElement);
  const boundary = event.shiftKey ? index <= 0 : index === controls.length - 1;
  if (boundary) {
    event.preventDefault();
    controls.at(event.shiftKey ? -1 : 0)?.focus();
  }
});
narrowLayout.addEventListener("change", () => {
  renderScope();
  syncEvidenceMode();
});
window.addEventListener("pageshow", (event) => {
  if (event.persisted) {
    investigations.load();
    if (state.workspace) loadWorkspace("load").then(() => {
      if (state.workspace) streamWorkspaceChanges();
    });
  }
});

let stopWorkspaceEvents;
window.addEventListener("pagehide", () => stopWorkspaceEvents?.());

function streamWorkspaceChanges() {
  stopWorkspaceEvents?.();
  const controller = new AbortController();
  let cursor = liveWorkspace?.cursor ?? 0;
  let timer;
  stopWorkspaceEvents = () => {
    clearTimeout(timer);
    controller.abort();
  };
  async function readPage() {
    let delay = 500;
    try {
      const path = liveMode ? livePath("events", {after: cursor}) : `/api/events?after=${cursor}`;
      const page = await request(path, "GET", controller.signal);
      cursor = page.cursor;
      if (page.reset || page.events.some((event) => liveMode || event.type === "workspace_changed")) {
        engineering.invalidate();
        refreshFromEvents();
      } else if (page.events.some((event) => event.batch_id)) {
        engineering.refreshQueue();
      }
    } catch (error) {
      if (controller.signal.aborted) return;
      if (error.status === 401) return;
      if (error.status && error.status < 500) {
        engineering.invalidate();
        refreshFromEvents();
        investigations.load();
        return;
      }
      delay = 2000;
    }
    if (!controller.signal.aborted) timer = setTimeout(readPage, delay);
  }
  readPage();
}

async function openSavedWorkspace(saved) {
  const reviewSearchPlan = takeSearchPlanRequest(requestedProject);
  liveMode = saved.live_available !== false;
  ui["open-provider-settings"].hidden = !liveMode;
  const active = saved.investigations.find(({id}) => id === (requestedProject ?? saved.default_id));
  state.noInvestigation = !active;
  if (!active) {
    renderWorkspace();
    return;
  }
  projectId = active.id;
  ui.search.value = liveMode ? "" : active.query || "";
  await loadWorkspace("load");
  if (liveMode && state.workspace && (!state.workspace.run || ["queued", "running"].includes(state.workspace.run.status))) selectTab("research");
  if (state.workspace) streamWorkspaceChanges();
  if (reviewSearchPlan && liveMode && state.workspace && !state.workspace.run) {
    await liveResearch.previewScope();
  }
}

investigations.load().then((saved) => {
  if (!saved) renderWorkspace();
});
