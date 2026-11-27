import {boundsOf, layoutRelationships, placeConnectionPins} from "./graph-layout.js";

export const relationshipStyles = Object.freeze({
  financing_target: Object.freeze({label: "Announced target", family: "target", state: "Proposed"}),
  financing_receipt: Object.freeze({label: "Confirmed receipt", family: "receipt", state: "Completed"}),
});

export function relationshipStyle(finding) {
  if (!finding.relationship && Object.hasOwn(relationshipStyles, finding.predicate)) return relationshipStyles[finding.predicate];
  return {
    label: finding.relationship || finding.predicate?.replaceAll("_", " ") || "Relationship",
    family: "relationship",
    state: finding.event_state?.replaceAll("_", " ") || "",
  };
}

export function relationshipProjectionKey(findings) {
  return JSON.stringify(findings.map(({claim_revision_id, subject, work}) => [
    claim_revision_id,
    [subject, work].map(({id, kind, name, image}) => [id, kind, name, image?.url, image?.label]),
  ]));
}

const svgNamespace = "http://www.w3.org/2000/svg";
const kindLabels = {
  person: "Person", organization: "Organization", place: "Place", work: "Work",
  event: "Event", concept: "Concept", other: "Other",
};
const laneOrder = Object.keys(relationshipStyles);
const localArtwork = "/fixtures/lantern-film.webp";
const boardByContainer = new WeakMap();
const MIN_ZOOM = 0.13;
const MAX_ZOOM = 2.2;
const PIN_SIZE = 44;
let boardCount = 0;

function element(tag, className, text) {
  const node = document.createElement(tag);
  node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function svgElement(tag, attributes) {
  const node = document.createElementNS(svgNamespace, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

function graphControl(label, text, callback) {
  const button = element("button", "graph-control", text);
  button.type = "button";
  button.setAttribute("aria-label", label);
  button.title = label;
  button.addEventListener("click", callback);
  return button;
}

function attachArtwork(card, entity, media, icon, description) {
  if (entity.image?.url !== localArtwork || typeof entity.image.label !== "string") return;
  const image = element("img", "node-image");
  const caption = element("span", "node-image-label", "Synthetic artwork");
  image.alt = "";
  image.title = entity.image.label;
  image.decoding = "async";
  image.hidden = true;
  caption.hidden = true;
  media.append(image);
  description.append(caption);
  image.addEventListener("load", () => {
    card.classList.add("has-image");
    icon.hidden = true;
    image.hidden = false;
    caption.hidden = false;
  }, {once: true});
  image.addEventListener("error", () => {
    image.remove();
    caption.remove();
  }, {once: true});
  image.src = localArtwork;
}

function revealOnKeyboardFocus(board, button, point) {
  button.addEventListener("focus", () => {
    if (button.matches(":focus-visible")) revealPoint(board, point);
  });
}

function nodeCard(board, entity) {
  const subject = entity.kind === "organization";
  const card = element("button", `graph-node node ${subject ? "node-subject" : "node-work"}`);
  card.type = "button";
  card.dataset.entity = entity.id;
  card.dataset.kind = entity.kind;
  card.setAttribute("aria-controls", board.neighborhood.id);
  card.setAttribute("aria-expanded", "false");
  card.title = `${entity.name} · ${kindLabels[entity.kind] || entity.kind}`;
  card.style.left = `${entity.x - entity.width / 2}px`;
  card.style.top = `${entity.y - entity.height / 2}px`;
  card.style.width = `${entity.width}px`;
  card.style.height = `${entity.height}px`;
  const media = element("span", "node-media");
  const icon = element("span", "node-icon");
  icon.setAttribute("aria-hidden", "true");
  media.append(icon);
  const description = element("span", "node-description");
  description.append(
    element("span", "node-type", kindLabels[entity.kind] || entity.kind),
    element("span", "node-name", entity.name),
  );
  attachArtwork(card, entity, media, icon, description);
  card.append(media, description);
  revealOnKeyboardFocus(board, card, entity);
  card.addEventListener("click", () => selectNeighborhood(board, entity.id));
  return card;
}

function connectionDetails(finding) {
  return [finding.money_original, finding.unit_label, finding.period].filter(Boolean).join(" · ");
}

function connectionName(finding) {
  const {label, state} = relationshipStyle(finding);
  return `${[label, connectionDetails(finding), state].filter(Boolean).join(", ")}. ${finding.subject.name} to ${finding.work.name}. Open evidence`;
}

function edgeButton(board, edge) {
  const {finding} = edge;
  const {label, family} = relationshipStyle(finding);
  const button = board.claimButton(finding, `graph-claim connection connection-${family}`);
  button.setAttribute("aria-label", connectionName(finding));
  const labelTag = element("span", "graph-claim-label");
  labelTag.setAttribute("aria-hidden", "true");
  labelTag.append(element("strong", "graph-claim-type", label));
  const details = connectionDetails(finding);
  if (details) labelTag.append(element("span", "graph-claim-amount", details));
  button.append(element("span", "graph-claim-pin"), labelTag);
  revealOnKeyboardFocus(board, button, edge.pin);
  return button;
}

function addArrows(svg, id) {
  const definitions = svgElement("defs", {});
  for (const family of ["target", "receipt", "relationship"]) {
    const marker = svgElement("marker", {
      id: `${id}-arrow-${family}`, viewBox: "0 0 9 9", refX: 8, refY: 4.5,
      markerWidth: 10, markerHeight: 10, markerUnits: "userSpaceOnUse", orient: "auto",
    });
    marker.append(svgElement("path", {"class": `graph-arrow-${family}`, d: "M0.6,0.8 L8,4.5 L0.6,8.2 L2.4,4.5 Z"}));
    definitions.append(marker);
  }
  svg.append(definitions);
}

function drawEdge(board, edge) {
  const {finding, path} = edge;
  const {family} = relationshipStyle(finding);
  const button = edgeButton(board, edge);
  const group = svgElement("g", {"class": `graph-edge graph-edge-${family}`});
  const hit = svgElement("path", {"class": "graph-thread-hit", d: path});
  const thread = svgElement("path", {
    "class": `graph-thread graph-thread-${family}`,
    d: path,
    "marker-end": `url(#${board.id}-arrow-${family})`,
  });
  const leader = svgElement("line", {
    "class": "graph-pin-leader", x1: edge.anchor.x, y1: edge.anchor.y, hidden: "",
  });
  hit.addEventListener("click", () => button.click());
  group.append(hit, thread, leader);
  board.svg.append(group);
  board.pins.append(button);
  return {...edge, group, button, leader};
}

function buildScene(board, findings) {
  board.layout = layoutRelationships(findings, laneOrder);
  board.plane.style.width = `${board.layout.bounds.x2 + 48}px`;
  board.plane.style.height = `${board.layout.bounds.y2 + 48}px`;
  board.nodes = new Map(board.layout.nodes.map((node) => [node.id, nodeCard(board, node)]));
  board.cards.replaceChildren(...board.nodes.values());
  board.svg.replaceChildren();
  addArrows(board.svg, board.id);
  board.pins.replaceChildren();
  board.edges = board.layout.edges.map((edge) => drawEdge(board, edge));
  board.fitMode = "initial";
}

function positionConnectionPins(board, left, top, scale, viewport) {
  const points = board.visibleEdges.map(({pin}) => ({x: left + pin.x * scale, y: top + pin.y * scale}));
  const cards = board.visibleNodes.map(({x, y, width, height}) => ({
    x1: left + (x - width / 2) * scale, x2: left + (x + width / 2) * scale,
    y1: top + (y - height / 2) * scale, y2: top + (y + height / 2) * scale,
  }));
  const positions = placeConnectionPins(points, cards, viewport, PIN_SIZE);
  for (const [index, {button, leader}] of board.visibleEdges.entries()) {
    const {x, y} = positions[index] ?? points[index];
    // A crowded marker is still reachable through its thread and by keyboard.
    button.classList.toggle("is-unplaced", !positions[index]);
    button.style.left = `${x}px`;
    button.style.top = `${y}px`;
    const shifted = x !== points[index].x || y !== points[index].y;
    leader.toggleAttribute("hidden", !shifted);
    if (shifted) {
      leader.setAttribute("x2", (x - left) / scale);
      leader.setAttribute("y2", (y - top) / scale);
    }
  }
}

function setCamera(board, x, y, scale) {
  board.camera = {x, y, scale};
  const {width, height} = board.viewport.getBoundingClientRect();
  const left = width / 2 - x * scale;
  const top = height / 2 - y * scale;
  board.plane.style.transform = `translate(${left}px, ${top}px) scale(${scale})`;
  board.cards.style.setProperty("--node-label-scale", String(Math.max(1, Math.min(1.46, 0.68 / scale))));
  board.viewport.classList.toggle("is-detail", scale >= 0.95);
  positionConnectionPins(board, left, top, scale, {width: board.viewport.clientWidth, height: board.viewport.clientHeight});
  board.zoomReadout.textContent = `${Math.round(scale * 100)}%`;
  board.zoomOut.disabled = scale <= MIN_ZOOM;
  board.zoomIn.disabled = scale >= MAX_ZOOM;
}

function fitBounds(board, bounds, scaleRange = [MIN_ZOOM, 1]) {
  const {width, height} = board.viewport.getBoundingClientRect();
  if (!width || !height) return false;
  const margin = Math.max(22, Math.min(width * 0.055, 42));
  const scale = Math.max(scaleRange[0], Math.min(scaleRange[1],
    (width - 2 * margin) / (bounds.x2 - bounds.x1), (height - 2 * margin) / (bounds.y2 - bounds.y1)));
  setCamera(board, (bounds.x1 + bounds.x2) / 2, (bounds.y1 + bounds.y2) / 2, scale);
  return true;
}

function fitVisible(board, initial = false) {
  if (!board.visibleNodes.length || !board.viewport.clientWidth) return;
  const compact = board.viewport.clientWidth < 520;
  const hub = board.layout.hub;
  if (compact && initial && board.visibleNodes.length > 12 && hub && board.active.has(hub.id)) {
    setCamera(board, hub.x, hub.y, 0.73);
  } else {
    fitBounds(board, boundsOf(board.visibleNodes), [MIN_ZOOM, compact ? 1.0 : 1.2]);
  }
}

function revealPoint(board, point) {
  if (!board.camera) return;
  const {x, y, scale} = board.camera;
  const {width, height} = board.viewport.getBoundingClientRect();
  if (Math.abs((point.x - x) * scale) <= width / 2 - 50 &&
    Math.abs((point.y - y) * scale) <= height / 2 - 45) return;
  board.fitMode = "manual";
  setCamera(board, point.x, point.y, scale);
}

function zoom(board, change) {
  if (!board.camera) return;
  board.fitMode = "manual";
  const {x, y, scale} = board.camera;
  setCamera(board, x, y, Math.max(MIN_ZOOM, Math.min(MAX_ZOOM, scale * change)));
}

function moveCamera(board, horizontal, vertical) {
  if (!board.camera) return;
  board.fitMode = "manual";
  const {x, y, scale} = board.camera;
  const bounds = board.layout.bounds;
  setCamera(board, Math.max(bounds.x1, Math.min(bounds.x2, x + horizontal / scale)),
    Math.max(bounds.y1, Math.min(bounds.y2, y + vertical / scale)), scale);
}

function clearNeighborhood(board) {
  for (const node of board.nodes.values()) {
    node.classList.remove("is-muted");
    node.setAttribute("aria-expanded", "false");
  }
  for (const edge of board.edges) {
    edge.button.classList.remove("is-muted");
    edge.group.classList.remove("is-muted");
  }
  board.neighborhood.replaceChildren();
  board.neighborhood.hidden = true;
  board.focused = null;
}

function fitPath(board) {
  if (!board.pathNodes?.length) return;
  fitBounds(board, boundsOf(board.pathNodes), [MIN_ZOOM, 1.2]);
}

function emphasizePath(board, pathClaimIds) {
  const ordered = new Map((pathClaimIds || []).map((id, index) => [id, index + 1]));
  const traced = board.visibleEdges.filter((edge) => ordered.has(edge.finding.claim_revision_id));
  const active = traced.length > 0 && traced.length === ordered.size;
  const previous = board.beforePath;
  const ids = new Set();
  if (active) {
    if (!previous && board.camera) {
      board.beforePath = {camera: board.camera, fitMode: board.fitMode, layout: board.layoutKey, visible: board.visibleKey};
    }
    clearNeighborhood(board);
    for (const {finding} of traced) {
      ids.add(finding.subject.id);
      ids.add(finding.work.id);
    }
  }
  board.viewport.classList.toggle("has-path", active);
  for (const [id, card] of board.nodes) card.classList.toggle("is-traced", ids.has(id));
  for (const edge of board.edges) {
    const step = active ? ordered.get(edge.finding.claim_revision_id) : null;
    edge.button.classList.toggle("is-traced", Boolean(step));
    edge.group.classList.toggle("is-traced", Boolean(step));
    const pin = edge.button.querySelector(".graph-claim-pin");
    pin.textContent = step || "";
    pin.setAttribute("aria-hidden", "true");
  }
  board.pathNodes = active ? board.visibleNodes.filter((node) => ids.has(node.id)) : [];
  if (active) {
    board.fitMode = "path";
    fitPath(board);
  } else if (previous) {
    board.beforePath = null;
    if (previous.layout === board.layoutKey && previous.visible === board.visibleKey) {
      const {x, y, scale} = previous.camera;
      board.fitMode = previous.fitMode;
      setCamera(board, x, y, scale);
    }
  }
}

function selectNeighborhood(board, entityId) {
  if (board.focused === entityId) {
    clearNeighborhood(board);
    return;
  }
  board.focused = entityId;
  const center = board.layout.byId.get(entityId);
  const edges = board.visibleEdges.filter(({finding}) => finding.subject.id === entityId || finding.work.id === entityId);
  const relatedIds = new Set([entityId]);
  const section = element("div", "graph-neighborhood-heading");
  const controls = element("div", "graph-neighborhood-controls");
  const endpoint = (role) => graphControl(`Set ${center.name} as path ${role}`, `Set as ${role}`, () => {
    board.viewport.dispatchEvent(new CustomEvent("path-endpoint", {bubbles: true, detail: {id: entityId, endpoint: role}}));
  });
  controls.append(endpoint("start"), endpoint("end"), graphControl("Clear node focus", "Clear focus", () => {
    clearNeighborhood(board);
    board.nodes.get(entityId).focus({preventScroll: true});
  }));
  section.append(element("h3", "", center.name), controls);
  const list = element("ul", "graph-neighborhood-list");
  for (const {finding} of edges) {
    const {label, family, state} = relationshipStyle(finding);
    const other = finding.subject.id === entityId ? finding.work : finding.subject;
    relatedIds.add(other.id);
    const item = element("li", "");
    const button = board.claimButton(finding, `graph-neighbor-claim connection-${family}`);
    const selected = board.visibleEdges.find((edge) => edge.finding === finding)?.button.getAttribute("aria-pressed");
    if (selected === "true") button.setAttribute("aria-pressed", "true");
    button.setAttribute("aria-label", connectionName(finding));
    button.append(element("strong", "", other.name), element("span", "", [label, connectionDetails(finding), state].filter(Boolean).join(" · ")));
    item.append(button);
    list.append(item);
  }
  for (const [id, node] of board.nodes) {
    node.classList.toggle("is-muted", !relatedIds.has(id));
    node.setAttribute("aria-expanded", String(id === entityId));
  }
  const focusedEdges = new Set(edges);
  for (const edge of board.visibleEdges) {
    edge.button.classList.toggle("is-muted", !focusedEdges.has(edge));
    edge.group.classList.toggle("is-muted", !focusedEdges.has(edge));
  }
  board.neighborhood.replaceChildren(section, list);
  board.neighborhood.hidden = false;
  board.fitMode = "manual";
  fitBounds(board, boundsOf([...relatedIds].map((id) => board.layout.byId.get(id))), [0.46, 1.24]);
}

function addInteraction(board) {
  const {viewport} = board;
  let drag = null;
  const stopDrag = () => {
    if (!drag) return;
    if (viewport.hasPointerCapture(drag.pointer)) viewport.releasePointerCapture(drag.pointer);
    drag = null;
    viewport.classList.remove("is-moving");
  };
  viewport.addEventListener("pointerdown", (event) => {
    if (!board.camera || event.button !== 0 || event.target.closest("button") ||
      (event.pointerType !== "mouse" && !board.touchPan)) return;
    drag = {pointer: event.pointerId, x: event.clientX, y: event.clientY, moving: false};
  });
  viewport.addEventListener("pointermove", (event) => {
    if (drag?.pointer !== event.pointerId) return;
    const dx = drag.x - event.clientX;
    const dy = drag.y - event.clientY;
    if (!drag.moving && Math.hypot(dx, dy) < 5) return;
    if (!drag.moving) {
      drag.moving = true;
      viewport.setPointerCapture(event.pointerId);
      viewport.classList.add("is-moving");
    }
    moveCamera(board, dx, dy);
    drag.x = event.clientX;
    drag.y = event.clientY;
  });
  for (const event of ["pointerup", "pointercancel", "lostpointercapture", "pointerleave"]) {
    viewport.addEventListener(event, (pointerEvent) => {
      if (event !== "pointerleave" || !viewport.hasPointerCapture(pointerEvent.pointerId)) stopDrag();
    });
  }
  viewport.addEventListener("keydown", (event) => {
    if (event.target !== viewport) return;
    const arrows = {ArrowLeft: [-65, 0], ArrowRight: [65, 0], ArrowUp: [0, -65], ArrowDown: [0, 65]};
    if (arrows[event.key]) moveCamera(board, ...arrows[event.key]);
    else if (event.key === "+" || event.key === "=") zoom(board, 1.35);
    else if (event.key === "-") zoom(board, 1 / 1.35);
    else if (event.key === "Home") board.fitButton.click();
    else return;
    event.preventDefault();
  });
}

function createBoard(container) {
  const board = {id: `graph-${++boardCount}`, visibleNodes: [], visibleEdges: [], active: new Set(), touchPan: false};
  board.viewport = element("div", "graph-viewport");
  board.viewport.id = `${board.id}-viewport`;
  board.viewport.tabIndex = 0;
  board.viewport.setAttribute("role", "region");
  board.viewport.setAttribute("aria-label", "Relationship graph. Arrow keys move the map, plus and minus zoom, Home fits findings.");
  board.plane = element("div", "graph-plane");
  board.svg = svgElement("svg", {"class": "graph-wires", "aria-hidden": "true"});
  board.cards = element("div", "graph-cards");
  board.pins = element("div", "graph-pins");
  board.pins.style.setProperty("--graph-pin-size", `${PIN_SIZE}px`);
  board.plane.append(board.svg, board.cards);
  board.viewport.append(board.plane, board.pins);

  board.neighborhood = element("section", "graph-neighborhood");
  board.neighborhood.id = `${board.id}-neighborhood`;
  board.neighborhood.setAttribute("aria-label", "Selected entity connections");
  board.neighborhood.hidden = true;
  const controls = element("div", "graph-controls");
  controls.setAttribute("role", "group");
  controls.setAttribute("aria-label", "Graph controls");
  board.fitButton = graphControl("Fit map", "Fit map", () => {
    clearNeighborhood(board);
    if (board.pathNodes?.length) {
      board.fitMode = "path";
      fitPath(board);
    } else {
      board.fitMode = "all";
      fitVisible(board);
    }
  });
  board.zoomOut = graphControl("Zoom out", "−", () => zoom(board, 1 / 1.35));
  board.zoomReadout = element("span", "graph-zoom-readout", "100%");
  board.zoomIn = graphControl("Zoom in", "+", () => zoom(board, 1.35));
  const pan = graphControl("Drag map", "Drag map", () => {
    board.touchPan = !board.touchPan;
    board.viewport.classList.toggle("allows-touch-drag", board.touchPan);
    pan.setAttribute("aria-pressed", String(board.touchPan));
  });
  pan.classList.add("graph-touch-control");
  pan.setAttribute("aria-pressed", "false");
  for (const button of [board.fitButton, board.zoomOut, board.zoomIn, pan]) {
    button.setAttribute("aria-controls", board.viewport.id);
  }
  controls.append(board.fitButton, board.zoomOut, board.zoomReadout, board.zoomIn, pan);
  container.replaceChildren(controls, board.viewport, board.neighborhood);
  addInteraction(board);
  board.observer = new ResizeObserver(() => {
    if (!board.viewport.clientWidth || !board.visibleNodes.length) return;
    if (board.fitMode === "path") fitPath(board);
    else if (board.fitMode !== "manual") fitVisible(board, board.fitMode === "initial");
    else if (board.camera) setCamera(board, board.camera.x, board.camera.y, board.camera.scale);
  });
  board.observer.observe(board.viewport);
  return board;
}

export function renderGraph(container, allFindings, visibleFindings, claimButton, pathClaimIds = null) {
  let board = boardByContainer.get(container);
  const findings = allFindings;
  const layoutKey = relationshipProjectionKey(findings);
  if (!visibleFindings.length) {
    if (board?.pathKey) {
      emphasizePath(board, null);
      board.pathKey = "";
    }
    container.hidden = true;
    if (board && board.layoutKey !== layoutKey) {
      board.observer.disconnect();
      container.replaceChildren();
      boardByContainer.delete(container);
    }
    return;
  }
  container.hidden = false;
  if (!board) {
    board = createBoard(container);
    boardByContainer.set(container, board);
  }
  board.claimButton = claimButton;
  const visibleKey = visibleFindings.map((finding) => finding.claim_revision_id).join("|");
  const pathKey = pathClaimIds?.join("|") || "";
  if (board.layoutKey === layoutKey && board.visibleKey === visibleKey) {
    if (board.pathKey !== pathKey) {
      emphasizePath(board, pathClaimIds);
      board.pathKey = pathKey;
    }
    return;
  }
  const layoutChanged = board.layoutKey !== layoutKey;
  if (layoutChanged) buildScene(board, findings);
  const visible = new Set(visibleFindings.map((finding) => finding.claim_revision_id));
  const active = new Set();
  board.visibleEdges = [];
  for (const edge of board.edges) {
    const shown = visible.has(edge.finding.claim_revision_id);
    edge.group.toggleAttribute("hidden", !shown);
    edge.button.hidden = !shown;
    if (shown) {
      board.visibleEdges.push(edge);
      active.add(edge.finding.subject.id);
      active.add(edge.finding.work.id);
    }
  }
  board.active = active;
  board.visibleNodes = board.layout.nodes.filter((node) => active.has(node.id));
  for (const [id, node] of board.nodes) node.hidden = !active.has(id);
  clearNeighborhood(board);
  board.layoutKey = layoutKey;
  board.visibleKey = visibleKey;
  board.fitMode = layoutChanged && findings.length === visible.size ? "initial" : "all";
  fitVisible(board, board.fitMode === "initial");
  emphasizePath(board, pathClaimIds);
  board.pathKey = pathKey;
}
