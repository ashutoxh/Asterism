import {relationshipProjectionKey, relationshipStyle} from "./graph.js";

export const MAX_PATH_LINKS = 8;
const compareText = (a, b) => a < b ? -1 : a > b ? 1 : 0;
const compareEntity = (a, b) => compareText(a.name, b.name) || compareText(a.id, b.id);
const entityTypes = {organization: "Organization", work: "Work"};

function receiptRank(finding) {
  return finding.predicate === "financing_receipt" ? 0 : 1;
}

function compareClaims(a, b) {
  return receiptRank(a) - receiptRank(b) || compareText(a.event_on || "", b.event_on || "") ||
    compareText(a.claim_revision_id, b.claim_revision_id);
}

function relationshipIndex(findings) {
  const entities = new Map();
  const neighbors = new Map();
  for (const finding of findings) {
    const {subject, work} = finding;
    if (subject.id === work.id) continue;
    for (const entity of [subject, work]) {
      if (!entities.has(entity.id)) entities.set(entity.id, entity);
      if (!neighbors.has(entity.id)) neighbors.set(entity.id, new Map());
    }
    const existing = neighbors.get(subject.id).get(work.id);
    if (!existing || compareClaims(finding, existing) < 0) {
      neighbors.get(subject.id).set(work.id, finding);
      neighbors.get(work.id).set(subject.id, finding);
    }
  }
  return {entities, neighbors};
}

function shortestPath(index, first, last, maxLinks) {
  const {entities, neighbors} = index;
  if (!entities.has(first) || !entities.has(last)) return {status: "missing", steps: []};
  if (first === last) return {status: "same", steps: []};
  const previous = new Map([[first, null]]);
  const queue = [first];
  for (let cursor = 0; cursor < queue.length && !previous.has(last); cursor++) {
    const node = queue[cursor];
    const next = [...neighbors.get(node).keys()].sort((a, b) => compareEntity(entities.get(a), entities.get(b)));
    for (const id of next) {
      if (previous.has(id)) continue;
      previous.set(id, node);
      queue.push(id);
    }
  }
  if (!previous.has(last)) return {status: "disconnected", steps: []};

  const steps = [];
  for (let id = last; id !== first;) {
    const start = previous.get(id);
    const finding = neighbors.get(start).get(id);
    steps.push({from: entities.get(start), to: entities.get(id), finding, reverse: finding.subject.id !== start});
    id = start;
  }
  if (steps.length > maxLinks) return {status: "limit", steps: []};
  return {status: "found", steps: steps.reverse()};
}

export function tracePath(findings, first, last, maxLinks = MAX_PATH_LINKS) {
  return shortestPath(relationshipIndex(findings), first, last, maxLinks);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function endpointField(id, name) {
  const field = element("div", "path-field");
  const label = element("label", "", name);
  label.htmlFor = id;
  const select = element("select");
  select.id = id;
  field.append(label, select);
  return {field, select};
}

function option(value, description) {
  const node = element("option", "", description);
  node.value = value;
  return node;
}

function fillEndpoint(select, entities) {
  const previous = select.value;
  select.replaceChildren(option("", "Choose an entity"));
  const labels = new Map();
  for (const entity of entities) {
    const label = `${entity.name} · ${entityTypes[entity.kind] || entity.kind}`;
    labels.set(label, (labels.get(label) || 0) + 1);
  }
  for (const entity of entities) {
    const label = `${entity.name} · ${entityTypes[entity.kind] || entity.kind}`;
    select.append(option(entity.id, labels.get(label) > 1 ? `${label} · ${entity.id.slice(0, 8)}` : label));
  }
  select.value = entities.some((entity) => entity.id === previous) ? previous : "";
  select.disabled = entities.length < 2;
}

function renderStep({from, to, finding, reverse}, position, claimButton) {
  const style = relationshipStyle(finding);
  const row = element("li", `path-step path-step-${style.family}`);
  const body = element("div", "path-step-text");
  const route = element("h4", "", `${from.name} → ${to.name}`);
  const statement = element("p", "path-statement", finding.statement);
  body.append(route, statement);
  if (reverse) {
    body.append(element("p", "path-direction", `Traced in reverse. Recorded direction is ${finding.subject.name} → ${finding.work.name}.`));
  }
  const button = claimButton(finding, "path-evidence");
  button.textContent = "View evidence";
  button.setAttribute("aria-label", `View evidence for step ${position + 1}. ${finding.statement}`);
  row.append(body, button);
  return row;
}

export function createPathExplorer(container, claimButton, onPathChange) {
  container.classList.add("path-explorer");
  const heading = element("h3", "path-heading", "Trace a relationship path");
  heading.id = `${container.id || "path-explorer"}-heading`;
  container.setAttribute("aria-labelledby", heading.id);
  const form = element("form", "path-form");
  const from = endpointField("path-from", "From");
  const to = endpointField("path-to", "To");
  const actions = element("div", "path-actions");
  const submit = element("button", "path-trace", "Trace path");
  submit.type = "submit";
  const clear = element("button", "path-clear", "Clear path");
  clear.type = "button";
  actions.append(submit, clear);
  form.append(from.field, to.field, actions);
  const status = element("p", "path-status");
  status.id = `${container.id || "path-explorer"}-status`;
  status.tabIndex = -1;
  status.setAttribute("role", "status");
  form.setAttribute("aria-describedby", status.id);
  const rule = element("p", "path-rule", "When two entities share several findings, the trace uses a completed receipt before an announced target. Each step links to its own evidence.");
  const results = element("ol", "path-results");
  results.setAttribute("aria-label", "Path steps in traversal order");
  container.replaceChildren(heading, form, status, rule, results);

  let index = relationshipIndex([]);
  let inputKey = null;
  let pathKey = "";
  let submitted = false;
  const messages = {
    missing: "Choose two entities from the current findings.",
    same: "Choose two different entities to trace a path.",
    disconnected: "No path connects those entities in the current findings.",
    limit: `The shortest path exceeds the ${MAX_PATH_LINKS}-link limit.`,
  };

  function show(result, message) {
    const steps = result?.steps || [];
    const ids = steps.map(({finding}) => finding.claim_revision_id);
    const nextKey = ids.join("|");
    const previousButtons = [...results.querySelectorAll("button[data-finding]")];
    const selected = previousButtons.filter((button) => button.getAttribute("aria-pressed") === "true")
      .map((button) => button.dataset.finding);
    const active = previousButtons.includes(document.activeElement) ? document.activeElement.dataset.finding : null;
    results.replaceChildren(...steps.map((step, position) => renderStep(step, position, claimButton)));
    for (const button of results.querySelectorAll("button[data-finding]")) {
      if (selected.includes(button.dataset.finding)) button.setAttribute("aria-pressed", "true");
      if (active === button.dataset.finding) button.focus({preventScroll: true});
    }
    results.hidden = !steps.length;
    rule.hidden = !steps.length;
    status.textContent = steps.length ? `${steps.length} ${steps.length === 1 ? "link" : "links"} in the shortest path.` : message;
    submit.disabled = !from.select.value || !to.select.value;
    clear.hidden = !from.select.value && !to.select.value && !submitted;
    if (pathKey !== nextKey) {
      pathKey = nextKey;
      onPathChange(ids.length ? ids : null);
    }
  }

  function trace() {
    submitted = true;
    const result = shortestPath(index, from.select.value, to.select.value, MAX_PATH_LINKS);
    show(result, messages[result.status] || "");
  }

  function clearSelection(message = "") {
    submitted = false;
    from.select.value = "";
    to.select.value = "";
    show(null, message);
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    trace();
  });
  clear.addEventListener("click", () => {
    clearSelection();
    from.select.focus();
  });
  for (const {select} of [from, to]) {
    select.addEventListener("change", () => {
      submitted = false;
      show(null, "");
    });
  }
  const map = container.closest(".map-view") || container.parentElement;
  map?.addEventListener("path-endpoint", (event) => {
    const {id, endpoint} = event.detail || {};
    const field = endpoint === "start" ? from : endpoint === "end" ? to : null;
    if (!field || !index.entities.has(id)) return;
    field.select.value = id;
    if (from.select.value && to.select.value) {
      trace();
      status.focus({preventScroll: true});
    } else {
      show(null, `Selected ${index.entities.get(id).name} as the ${endpoint}.`);
    }
  });

  function update(findings) {
    const nextKey = relationshipProjectionKey(findings);
    if (nextKey === inputKey) return;
    inputKey = nextKey;
    index = relationshipIndex(findings);
    const previous = [from.select.value, to.select.value];
    const entities = [...index.entities.values()].sort(compareEntity);
    fillEndpoint(from.select, entities);
    fillEndpoint(to.select, entities);
    container.hidden = !entities.length;
    const missing = previous.some((id) => id && !index.entities.has(id));
    if (submitted && !missing) trace();
    else {
      submitted = false;
      show(null, missing ? "A selected entity is outside the current findings." : "");
    }
  }

  update([]);
  return {update, reset: clearSelection};
}
