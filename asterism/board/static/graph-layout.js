const NODE_WIDTH = 144;
const NODE_HEIGHT = 64;
const NODE_GAP = 28;
const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5));
const compareIds = (left, right) => left < right ? -1 : left > right ? 1 : 0;
const PIN_GAP = 4;
const PIN_OFFSETS = [0, -1, 1, -2, 2, -3, 3, -4, 4];
const PIN_CANDIDATES = PIN_OFFSETS.flatMap((y) => PIN_OFFSETS.map((x) => ({x, y})))
  .sort((left, right) => left.x ** 2 + left.y ** 2 - right.x ** 2 - right.y ** 2);

export function placeConnectionPins(points, cards, {width, height}, size) {
  const placed = [];
  const spacing = size + PIN_GAP;
  const half = size / 2;
  return points.map((point) => {
    if (point.x < 0 || point.x > width || point.y < 0 || point.y > height) return null;
    // Tap targets keep their CSS size as the graph zooms. Reserve the nearest
    // open space so neither nearby pins nor cards lose their pointer targets.
    for (const offset of PIN_CANDIDATES) {
      const x = point.x + offset.x * spacing / 2;
      const y = point.y + offset.y * spacing / 2;
      if (x < half || x > width - half || y < half || y > height - half) continue;
      if (placed.some((other) => Math.abs(other.x - x) < spacing && Math.abs(other.y - y) < spacing)) continue;
      if (cards.some((card) =>
        x + half > card.x1 && x - half < card.x2 && y + half > card.y1 && y - half < card.y2)) continue;
      const position = {x, y};
      placed.push(position);
      return position;
    }
    return null;
  });
}

function compareNodes(left, right) {
  return compareIds(left.name, right.name) || compareIds(left.id, right.id);
}

function findComponents(nodes) {
  const remaining = new Set(nodes.map((node) => node.id));
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const components = [];
  for (const entry of nodes) {
    if (!remaining.delete(entry.id)) continue;
    const component = [entry];
    for (let index = 0; index < component.length; index++) {
      for (const id of component[index].neighbors) {
        if (remaining.delete(id)) component.push(byId.get(id));
      }
    }
    component.sort((left, right) => right.neighbors.size - left.neighbors.size || compareNodes(left, right));
    components.push(component);
  }
  return components.sort((left, right) => right.length - left.length || compareNodes(left[0], right[0]));
}

function repel(left, right) {
  const dx = left.x - right.x;
  const dy = left.y - right.y;
  const distance = Math.max(1, Math.hypot(dx, dy));
  const amount = 2400 / (distance * distance);
  left.fx += dx * amount;
  left.fy += dy * amount;
  right.fx -= dx * amount;
  right.fy -= dy * amount;
}

function attract(left, right) {
  const dx = left.x - right.x;
  const dy = left.y - right.y;
  const distance = Math.max(1, Math.hypot(dx, dy));
  const amount = (distance - 108) * 0.21 / distance;
  left.fx -= dx * amount;
  left.fy -= dy * amount;
  right.fx += dx * amount;
  right.fy += dy * amount;
}

function spreadCards(nodes) {
  for (let pass = 0; pass < 220; pass++) {
    let touched = false;
    for (let index = 0; index < nodes.length; index++) {
      const left = nodes[index];
      for (const right of nodes.slice(index + 1)) {
        const dx = left.x - right.x;
        const dy = left.y - right.y;
        const overlapX = NODE_WIDTH + NODE_GAP - Math.abs(dx);
        const overlapY = NODE_HEIGHT + NODE_GAP - Math.abs(dy);
        if (overlapX < 0.1 || overlapY < 0.1) continue;
        touched = true;
        if (overlapX <= overlapY * 1.32) {
          const push = (overlapX + 0.1) * (dx < 0 ? -0.5 : 0.5);
          left.x += push;
          right.x -= push;
        } else {
          const push = (overlapY + 0.1) * (dy < 0 ? -0.5 : 0.5);
          left.y += push;
          right.y -= push;
        }
      }
    }
    if (!touched) return;
  }
}

function orient(nodes) {
  const mx = nodes.reduce((sum, node) => sum + node.x, 0) / nodes.length;
  const my = nodes.reduce((sum, node) => sum + node.y, 0) / nodes.length;
  const xx = nodes.reduce((sum, node) => sum + (node.x - mx) ** 2, 0);
  const yy = nodes.reduce((sum, node) => sum + (node.y - my) ** 2, 0);
  const xy = nodes.reduce((sum, node) => sum + (node.x - mx) * (node.y - my), 0);
  const angle = 0.5 * Math.atan2(2 * xy, xx - yy);
  const c = Math.cos(angle);
  const s = Math.sin(angle);
  for (const point of nodes) {
    const {x, y} = point;
    point.x = x * c + y * s;
    point.y = (-x * s + y * c) * 0.7;
  }
  // Position the high-degree end toward the entrance of an elongated component.
  if (nodes[0].x > nodes.reduce((sum, node) => sum + node.x, 0) / nodes.length) {
    for (const node of nodes) node.x *= -1;
  }
}

function positionComponent(nodes, pairs) {
  if (nodes.length === 2) {
    const subject = nodes.find((node) => node.kind === "organization") || nodes[0];
    const work = nodes.find((node) => node !== subject);
    Object.assign(subject, {x: 0, y: 0});
    Object.assign(work, {x: 504, y: 0});
    return;
  }
  const byId = new Map(nodes.map((node) => [node.id, node]));
  const springs = pairs.filter((pair) => byId.has(pair.subject)).map((pair) => [byId.get(pair.subject), byId.get(pair.work)]);
  for (const [index, node] of nodes.entries()) {
    node.x = Math.cos(index * GOLDEN_ANGLE) * Math.sqrt(index) * 72;
    node.y = Math.sin(index * GOLDEN_ANGLE) * Math.sqrt(index) * 72;
  }
  for (let step = 0; step < 280; step++) {
    const temperature = 26 * (1 - step / 280) + 0.4;
    for (const node of nodes) {
      node.fx = -node.x * 0.25;
      node.fy = -node.y * 0.25;
    }
    for (let left = 0; left < nodes.length; left++) {
      for (let right = left + 1; right < nodes.length; right++) repel(nodes[left], nodes[right]);
    }
    for (const [left, right] of springs) attract(left, right);
    for (const node of nodes) {
      const force = Math.max(temperature, Math.hypot(node.fx, node.fy));
      node.x += node.fx * temperature / force;
      node.y += node.fy * temperature / force;
    }
  }
  orient(nodes);
  spreadCards(nodes);
}

export function boundsOf(nodes) {
  return {
    x1: Math.min(...nodes.map((node) => node.x - NODE_WIDTH / 2)),
    y1: Math.min(...nodes.map((node) => node.y - NODE_HEIGHT / 2)),
    x2: Math.max(...nodes.map((node) => node.x + NODE_WIDTH / 2)),
    y2: Math.max(...nodes.map((node) => node.y + NODE_HEIGHT / 2)),
  };
}

function port(node, direction, padding = 0) {
  const multiplier = Math.min(
    (NODE_WIDTH / 2 + padding) / Math.max(0.001, Math.abs(direction.x)),
    (NODE_HEIGHT / 2 + padding) / Math.max(0.001, Math.abs(direction.y)),
  );
  return {x: node.x + direction.x * multiplier, y: node.y + direction.y * multiplier};
}

function onCurve(start, curve, end, position) {
  const inverse = 1 - position;
  return {
    x: inverse ** 2 * start.x + 2 * inverse * position * curve.x + position ** 2 * end.x,
    y: inverse ** 2 * start.y + 2 * inverse * position * curve.y + position ** 2 * end.y,
  };
}

function loopRoutes(pair, node) {
  const {x, y} = node;
  return pair.findings.map((finding, index) => {
    const reach = 20 + index * 13;
    const start = {x: x + NODE_WIDTH / 2, y: y + 6};
    const control = {x: start.x + reach, y: y + NODE_HEIGHT / 2 + reach};
    const end = {x: x + 27, y: y + NODE_HEIGHT / 2 + 4};
    const pin = onCurve(start, control, end, 0.44);
    return {
      finding, path: `M${start.x},${start.y} Q${control.x},${control.y} ${end.x},${end.y}`,
      pin, anchor: pin,
    };
  });
}

function route(pair, byId, nodes, reverse) {
  const subject = byId.get(pair.subject);
  const work = byId.get(pair.work);
  if (subject === work) return loopRoutes(pair, subject);
  const dx = work.x - subject.x;
  const dy = work.y - subject.y;
  const length = Math.max(1, Math.hypot(dx, dy));
  const midpoint = {x: (subject.x + work.x) / 2, y: (subject.y + work.y) / 2};
  const normal = {x: -dy / length, y: dx / length};
  const intermediates = nodes.filter((node) => node !== subject && node !== work &&
    Math.hypot(node.x - midpoint.x, node.y - midpoint.y) < length / 2 + 105);
  const best = [0, 32, -32, 64, -64, 112, -112, 172, -172].map((bend) => {
    const curve = {x: midpoint.x + normal.x * bend, y: midpoint.y + normal.y * bend};
    let score = Math.abs(bend) * 0.012;
    for (let step = 1; step < 14; step++) {
      const point = onCurve(subject, curve, work, step / 14);
      for (const node of intermediates) {
        if (Math.abs(node.x - point.x) < NODE_WIDTH / 2 + 12 && Math.abs(node.y - point.y) < NODE_HEIGHT / 2 + 12) score += 12;
      }
    }
    return {bend, score};
  }).sort((left, right) => left.score - right.score)[0].bend;

  return pair.findings.map((finding, index) => {
    const lane = reverse ? 28 + index * 28 : (index - (pair.findings.length - 1) / 2) * 28;
    const bend = best + lane;
    const curve = {x: midpoint.x + normal.x * bend, y: midpoint.y + normal.y * bend};
    const start = port(subject, {x: curve.x - subject.x, y: curve.y - subject.y});
    const end = port(work, {x: curve.x - work.x, y: curve.y - work.y}, 4);
    const fraction = pair.findings.length === 1 ? 0.5 : 0.28 + index / (pair.findings.length - 1) * 0.44;
    const pin = onCurve(start, curve, end, fraction);
    const span = 15 + Math.abs(lane) * 0.1;
    return {
      finding,
      path: `M${start.x.toFixed(1)},${start.y.toFixed(1)} Q${curve.x.toFixed(1)},${curve.y.toFixed(1)} ${end.x.toFixed(1)},${end.y.toFixed(1)}`,
      pin: {x: pin.x + normal.x * Math.sign(lane) * span, y: pin.y + normal.y * Math.sign(lane) * span},
      anchor: pin,
    };
  });
}

export function layoutRelationships(findings, laneOrder) {
  const byId = new Map();
  const pairs = new Map();
  for (const finding of findings) {
    const {subject, work} = finding;
    for (const entity of [subject, work]) {
      if (!byId.has(entity.id)) byId.set(entity.id, {...entity, neighbors: new Set()});
    }
    byId.get(subject.id).neighbors.add(work.id);
    byId.get(work.id).neighbors.add(subject.id);
    const key = `${subject.id}:${work.id}`;
    if (!pairs.has(key)) pairs.set(key, {subject: subject.id, work: work.id, findings: []});
    pairs.get(key).findings.push(finding);
  }
  for (const pair of pairs.values()) {
    pair.findings.sort((left, right) => laneOrder.indexOf(left.predicate) - laneOrder.indexOf(right.predicate) ||
      compareIds(left.claim_revision_id, right.claim_revision_id));
  }
  const nodes = [...byId.values()].sort(compareNodes);
  const components = findComponents(nodes);
  const allPairs = [...pairs.values()];
  let nextX = 0;
  let nextY = 0;
  let rowHeight = 0;
  let preferredWidth = 1150;
  for (const component of components) {
    positionComponent(component, allPairs);
    const {x1, y1, x2, y2} = boundsOf(component);
    const width = x2 - x1;
    preferredWidth = Math.max(preferredWidth, width);
    if (nextX && nextX + width > preferredWidth + 44) {
      nextX = 0;
      nextY += rowHeight + 90;
      rowHeight = 0;
    }
    for (const node of component) {
      node.x += nextX - x1 + 48;
      node.y += nextY - y1 + 48;
      node.width = NODE_WIDTH;
      node.height = NODE_HEIGHT;
    }
    nextX += width + 105;
    rowHeight = Math.max(rowHeight, y2 - y1);
  }
  const edges = allPairs.flatMap((pair) => route(pair, byId, nodes, pairs.has(`${pair.work}:${pair.subject}`)));
  return {nodes, byId, edges, hub: components[0]?.[0], bounds: boundsOf(nodes)};
}
