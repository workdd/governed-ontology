// One set of places for all the loads of a role, so that going from load to load changes what is drawn and never where.
// Worked out from the ids alone: the same data gives the same picture, on every screen and after every reload.

export const BOX = { w: 800, h: 540 };  // the size it is made for, in pixels at zoom 1
export const MOST = 3000;  // above this many nodes they stand in rows, label by label
const PAIRS = 1.2e8;  // about a second of work, whatever the number of nodes

/** A number in [0, 1) from a text. */
export function hash(text) {
  let h = 2166136261;
  for (let i = 0; i < text.length; i++) h = Math.imul(h ^ text.charCodeAt(i), 16777619);
  h = Math.imul(h ^ (h >>> 15), 2246822507);
  h = Math.imul(h ^ (h >>> 13), 3266489909);
  return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
}
/** The place of a node that no load listed, in a sample of a large graph: from its id too, so it does not depend on what was looked at before. */
export const spot = (id) => ({ x: BOX.w * (0.05 + 0.9 * hash(id)), y: BOX.h * (0.05 + 0.85 * hash(`${id}|y`)) });

/**
 * ids: every node of every load. links: [id, id]. crowds: for each load the nodes it marks, as {id, up, down, side}:
 * the pixels a marked node takes around its centre, with its name. Returns a Map of id to {x, y}.
 */
export function layout(ids, links, crowds) {
  const names = [...new Set(ids)].sort(), n = names.length, at = new Map(names.map((id, i) => [id, i]));
  if (n > MOST) return rows(names);
  const x = new Float64Array(n), y = new Float64Array(n), linked = new Uint8Array(n);
  const pairs = [...new Set(links.filter(([a, b]) => a !== b && at.has(a) && at.has(b)).map((l) => [...l].sort().join("\n")))].sort().map((l) => l.split("\n").map((id) => at.get(id)));
  for (const [a, b] of pairs) linked[a] = linked[b] = 1;
  const net = names.map((_, i) => i).filter((i) => linked[i]), lone = names.map((_, i) => i).filter((i) => !linked[i]);
  const line = Math.max(1, Math.min(lone.length, Math.max(14, Math.ceil(Math.sqrt(lone.length * 4))))), deep = Math.ceil(lone.length / line);  // nodes without a link: rows below
  const band = !lone.length ? 0 : net.length ? Math.min(BOX.h * 0.4, deep * 46) : BOX.h, tall = BOX.h - band;
  lone.forEach((i, k) => { x[i] = (BOX.w * ((k % line) + 0.5)) / line; y[i] = tall + (band * (Math.floor(k / line) + 0.4)) / deep; });
  if (net.length) force(names, x, y, net, pairs, tall);
  room(x, y, crowds.map((c) => c.filter((m) => at.has(m.id)).map((m) => ({ ...m, i: at.get(m.id) }))));
  return new Map(names.map((id, i) => [id, { x: x[i], y: y[i] }]));
}

/** Linked nodes near each other, all of them apart, then stretched to fill the box. */
function force(names, x, y, net, pairs, tall) {
  const m = net.length, k = 0.8 * Math.sqrt((BOX.w * tall) / m), dx = new Float64Array(x.length), dy = new Float64Array(x.length);
  for (const i of net) { x[i] = BOX.w * hash(names[i]); y[i] = tall * hash(`${names[i]}|y`); }
  const rounds = Math.round(Math.min(400, Math.max(25, PAIRS / (m * m))));
  for (let round = 0; round < rounds; round++) {
    dx.fill(0); dy.fill(0);
    for (let p = 0; p < m; p++) {
      const i = net[p];
      for (let q = p + 1; q < m; q++) {
        const j = net[q], ex = x[i] - x[j], ey = y[i] - y[j], f = (k * k) / Math.max(1, ex * ex + ey * ey);
        dx[i] += ex * f; dy[i] += ey * f; dx[j] -= ex * f; dy[j] -= ey * f;
      }
      dx[i] += (BOX.w / 2 - x[i]) * 0.35; dy[i] += (tall / 2 - y[i]) * 0.6;
    }
    for (const [a, b] of pairs) {
      const ex = x[a] - x[b], ey = y[a] - y[b], f = Math.hypot(ex, ey) / k;
      dx[a] -= ex * f; dy[a] -= ey * f; dx[b] += ex * f; dy[b] += ey * f;
    }
    const most = 0.12 * BOX.w * (1 - round / rounds) + 0.5;
    for (const i of net) { const far = Math.hypot(dx[i], dy[i]) || 1, step = Math.min(far, most) / far; x[i] += dx[i] * step; y[i] += dy[i] * step; }
  }
  for (const [v, size] of [[x, BOX.w], [y, tall]]) {
    let low = Infinity, high = -Infinity;
    for (const i of net) { low = Math.min(low, v[i]); high = Math.max(high, v[i]); }
    for (const i of net) v[i] = high > low ? size * (0.03 + (0.94 * (v[i] - low)) / (high - low)) : size / 2;
  }
}

/** Move nodes apart until no two that one load marks cover each other or each other's names, and no two dots touch. */
function room(x, y, crowds) {
  const n = x.length, size = new Map(), pairs = new Map();
  for (const crowd of crowds) for (const m of crowd) {  // a node keeps the most room it needs in any load
    const s = size.get(m.i) || { up: 0, down: 0, side: 0 };
    size.set(m.i, { up: Math.max(s.up, m.up), down: Math.max(s.down, m.down), side: Math.max(s.side, m.side) });
  }
  for (const crowd of crowds) for (let a = 0; a < crowd.length; a++) for (let b = a + 1; b < crowd.length; b++) {
    const [i, j] = [crowd[a].i, crowd[b].i].sort((p, q) => p - q);
    pairs.set(i * n + j, [i, j]);
  }
  const together = [...pairs.values()], gap = Math.min(13, 0.7 * Math.sqrt((BOX.w * BOX.h) / Math.max(1, n)));
  const rounds = Math.round(Math.min(300, Math.max(20, PAIRS / (n * n + 2 * together.length))));
  for (let round = 0; round < rounds; round++) {
    let calm = true;
    for (const [i, j] of together) {
      const a = size.get(i), b = size.get(j), ex = x[j] - x[i], ey = y[j] - y[i];
      const ox = a.side + b.side - Math.abs(ex), oy = (ey > 0 ? a.down + b.up : a.up + b.down) - Math.abs(ey);
      if (ox <= 0.5 || oy <= 0.5) continue;
      calm = false;
      if (ox < oy) { const by = (ex < 0 ? -ox : ox) * 0.3; x[i] -= by; x[j] += by; } else { const by = (ey < 0 ? -oy : oy) * 0.3; y[i] -= by; y[j] += by; }
    }
    for (let i = 0; i < n; i++) for (let j = i + 1; j < n; j++) {
      const ex = x[j] - x[i];
      if (ex > gap || ex < -gap) continue;
      const ey = y[j] - y[i], far = Math.hypot(ex, ey);
      if (far >= gap) continue;
      const by = (gap - far) * 0.3, [ux, uy] = far > 0.01 ? [ex / far, ey / far] : [1, 0];
      x[i] -= ux * by; y[i] -= uy * by; x[j] += ux * by; y[j] += uy * by;
      if (gap - far > 1) calm = false;
    }
    for (let i = 0; i < n; i++) {
      const s = size.get(i) || { up: 8, down: 8, side: 8 };
      x[i] = Math.min(BOX.w - s.side, Math.max(s.side, x[i]));
      y[i] = Math.min(BOX.h - s.down, Math.max(s.up, y[i]));
    }
    if (calm) break;
  }
}

function rows(names) {
  const wide = Math.ceil(Math.sqrt((names.length * BOX.w) / BOX.h)), deep = Math.ceil(names.length / wide);
  return new Map(names.map((id, i) => [id, { x: (BOX.w * ((i % wide) + 0.5)) / wide, y: (BOX.h * (Math.floor(i / wide) + 0.5)) / deep }]));
}
