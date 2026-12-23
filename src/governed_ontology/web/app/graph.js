// The graph canvas: one Cytoscape instance that keeps every node where it was when the role or the time changes,
// so that what differs between two views is what appears and disappears.
import { INK, SIGN, fieldsOf, saying, was } from "./diff.js";
import { COLORS, OTHER, SHAPES } from "./dom.js";
import { BOX, spot } from "./layout.js";
import { t } from "./strings.js";

const calm = matchMedia("(prefers-reduced-motion: reduce)").matches;
export const idOf = (label, key) => `${label}|${key}`;

const STYLE = [
  { selector: "node", style: {
    label: "data(text)", "font-size": "data(font)", "font-family": "-apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif", color: "#24292b", "text-valign": "bottom", "text-margin-y": 4,
    "text-background-color": "#fff", "text-background-opacity": 0.75, "text-background-padding": 1, "min-zoomed-font-size": 7,
    "text-max-width": "data(room)", "text-wrap": "ellipsis", width: "data(size)", height: "data(size)", "background-color": "data(color)", shape: "data(shape)",
    "border-width": 1.5, "border-color": "#fff" } },
  { selector: "edge", style: {
    width: 1.3, "line-color": "#bcc5c1", "target-arrow-color": "#bcc5c1", "target-arrow-shape": "triangle", "arrow-scale": 0.8, "curve-style": "bezier" } },
  { selector: "edge.fine", style: { width: 0.7, "arrow-scale": 0.45 } },
  { selector: "node.unnamed", style: { label: "" } },  // until the reader zooms in
  { selector: ".quiet", style: { opacity: 0.22, label: "" } },
  { selector: "node.beside", style: { opacity: 0.8, label: "data(shown)", "font-size": "data(font)", "text-max-width": "data(room)", "min-zoomed-font-size": 0 } },
  { selector: ".faded", style: { opacity: 0.3 } },
  { selector: "edge.near", style: {
    label: "data(name)", "font-size": 9, color: "#4c5653", "text-rotation": "autorotate", "text-background-color": "#fff", "text-background-opacity": 0.9,
    "text-background-padding": 2, "line-color": "#1f6f78", "target-arrow-color": "#1f6f78", width: 2, "min-zoomed-font-size": 7 } },
  // a change: larger, on top, with a heavy ring, and a sign before its name. Every kind has the same size, ring and colour. Sizes are kept on the screen, whatever the zoom (#scale)
  { selector: "node.mark", style: {
    width: "data(size)", height: "data(size)", "z-index": "data(level)", "border-width": "data(ring)", "border-color": "data(ink)", "outline-width": "data(gap)", "outline-color": "#fff",
    label: "data(shown)", "font-size": "data(font)", "font-weight": 700, "text-max-width": "data(room)", "text-wrap": "wrap", "min-zoomed-font-size": 0, "text-background-opacity": 0.92, "text-background-padding": "data(gap)",
    "text-valign": "data(down)", "text-halign": "data(along)", "text-margin-x": "data(mx)", "text-margin-y": "data(my)", "text-justification": "data(justify)", color: "#7c2d12" } },
  { selector: "node.mark.removed", style: { "background-opacity": 0.1, "border-style": "dashed" } },
  { selector: "node.mark.hint", style: { "background-opacity": 1, "border-style": "solid", "outline-width": 0, "font-weight": 400, color: "#24292b" } },  // one of two graphs side by side: only a thin ring
  { selector: "node.named", style: { label: "data(shown)", "font-size": "data(font)", "text-max-width": "data(room)", "min-zoomed-font-size": 0, "text-margin-y": "data(my)" } },
  { selector: "edge.mark", style: { width: "data(wide)", "line-color": "data(ink)", "target-arrow-color": "data(ink)", "arrow-scale": 1.1, "z-index": "data(level)" } },
  { selector: "edge.mark.removed, edge.mark.was", style: { "line-style": "dashed" } },
  { selector: "edge.mark.changed", style: {
    label: "data(shown)", "font-size": "data(font)", "font-weight": 700, color: "#7c2d12", "text-rotation": "none", "text-wrap": "wrap", "text-max-width": "data(room)", "text-background-color": "#fff", "text-background-opacity": 0.92, "text-background-padding": 2, "min-zoomed-font-size": 0 } },
  { selector: ".aside", style: { opacity: 0.13, label: "" } },
  { selector: ".quiet.faded, .aside.faded", style: { opacity: 0.1 } },
  { selector: ".lit", style: { opacity: 1 } },
  { selector: "node.unnamed.lit, node.named.lit, node.quiet.lit, node.beside.lit", style: { label: "data(text)" } },
  { selector: "node.mark.lit", style: { label: "data(said)", "z-index": 60 } },
  { selector: "edge.mark.changed.lit", style: { label: "data(said)" } },
  { selector: "node:selected", style: { "underlay-color": "#1f6f78", "underlay-opacity": 0.22, "underlay-padding": 9, "underlay-shape": "ellipse", "font-weight": 700 } },
  { selector: "node.model", style: {
    shape: "round-rectangle", width: 150, height: 54, "text-valign": "center", "text-margin-y": 0, "text-wrap": "wrap", "text-max-width": 140,
    "font-size": 13, "font-weight": 600, "text-background-opacity": 0, "min-zoomed-font-size": 0,
    "background-color": "#fff", "border-width": 3, "border-color": "data(color)" } },
  { selector: "node.model.denied", style: {
    "background-color": "#eef1ef", color: "#6d7472", "border-width": 1.5, "border-style": "dashed", "border-color": "#a3aca8" } },
  { selector: "edge.model", style: {
    label: "data(name)", "font-size": 11, color: "#4c5653", "text-background-color": "#fff", "text-background-opacity": 0.9, "text-background-padding": 3,
    width: 1.8, "line-color": "#7d8683", "target-arrow-color": "#7d8683", "control-point-step-size": 60, "text-wrap": "wrap" } },
  { selector: "edge.model.denied", style: { "line-style": "dashed", "line-color": "#c3cac6", "target-arrow-color": "#c3cac6", color: "#8b9390" } },
];

const textOf = (c) => c.text || (c.properties?.id !== undefined ? `#${c.properties.id}` : c.key);

const ORDER = ["changed", "removed", "added"];  // who gets a name first where there is no room for all
/** Pixels across the mark of a change. */
const SIZE = 30, SMALL = 18, HINT = 15;  // small: where one load marks very many
const across = (e, many) => (e.hasClass("hint") ? HINT : many ? SMALL : SIZE);
const pen = document.createElement("canvas").getContext("2d");
const FACE = "-apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif";

const BLANK = { shown: "", said: "", font: 11, room: 110, ring: 3, gap: 2, wide: 2.4, down: "bottom", along: "center", mx: 0, my: 5, justify: "center" };  // until #scale

/** The size a name takes at 12 px. */
function sizeOf(text) {
  pen.font = `700 12px ${FACE}`;
  const lines = text.split("\n");
  return { w: Math.max(...lines.map((l) => pen.measureText(l).width)) + 6, h: 15 * lines.length + 2 };
}

/** What to draw to show the changes D on the graph G: also what is gone, and for each change a mark {change, says, was}. */
export function overlay(g, d) {
  const vertices = [...g.vertices], edges = [...g.edges], marks = new Map(), have = new Set(vertices.map((v) => idOf(v.label, v.key)));
  for (const c of d.changes.filter((x) => x.kind === "vertex")) {
    const id = idOf(c.label, c.key);
    if (!have.has(id)) { vertices.push({ label: c.label, key: c.key, text: textOf(c), properties: c.properties || {} }); have.add(id); }
    marks.set(id, { change: c.change, says: saying(c.fields) });
  }
  const need = ([label, key]) => {  // a sample may leave out the end of a changed link, and a link needs both to be drawn
    if (!have.has(idOf(label, key))) { vertices.push({ label, key, text: key, properties: {} }); have.add(idOf(label, key)); }
  };
  const name = (e) => vertices.find((v) => v.label === e[0] && v.key === e[1])?.text || e[1];
  const links = new Set(edges.map((e) => `${e.label}|${idOf(...e.from)}|${idOf(...e.to)}`));
  for (const c of d.changes.filter((x) => x.kind === "edge")) {
    for (const end of [c.from, c.to, c.was_from, c.was_to]) if (end) need(end);
    edges.push({ label: c.label, from: c.from, to: c.to });
    const id = `${c.label}|${idOf(...c.from)}|${idOf(...c.to)}`, other = marks.get(id);
    if (c.change === "changed" || other?.change !== "changed" || other.was) marks.set(id, { change: c.change, says: saying(fieldsOf(c, name)) });
    const old = c.was_from && `${c.label}|${idOf(...c.was_from)}|${idOf(...c.was_to)}`;
    if (old && !marks.has(old) && !links.has(old)) {  // where it led before: dashed, but one change and not a removal
      edges.push({ label: c.label, from: c.was_from, to: c.was_to });
      marks.set(old, { change: "changed", says: t("explore.before"), was: true });
    }
  }
  return { vertices, edges, marks };
}

/** The graph G before or after the changes D, with a light mark on the nodes that change: {vertices, edges, marks}. Its values are those of then. */
export function moment(g, d, after) {
  const vertices = [...g.vertices], edges = [...g.edges], marks = new Map(), have = new Set(vertices.map((v) => idOf(v.label, v.key)));
  for (const c of d.changes) {
    if (c.change === (after ? "removed" : "added")) continue;
    if (c.kind === "vertex") {
      const id = idOf(c.label, c.key);
      if (!have.has(id)) { vertices.push({ label: c.label, key: c.key, text: textOf(c), properties: c.properties || {} }); have.add(id); }  // not in the sample
      marks.set(id, { change: c.change, says: was(c.fields, after), hint: true });
    } else if (c.change === "changed") {
      const [from, to] = after || !c.was_from ? [c.from, c.to] : [c.was_from, c.was_to];
      if (!have.has(idOf(...from)) || !have.has(idOf(...to))) continue;
      const id = `${c.label}|${idOf(...from)}|${idOf(...to)}`;
      edges.push({ label: c.label, from, to });
      marks.set(id, { change: "changed", says: was(c.fields, after), hint: true });
    }
  }
  return { vertices, edges, marks };
}

/** The pixels that the marked nodes of one load take around their centres, with their names below them. */
export function roomOf(vertices, marks) {
  const nodes = vertices.filter((v) => marks.has(idOf(v.label, v.key))), many = nodes.length > 60;
  return nodes.map((v) => {
    const id = idOf(v.label, v.key), m = marks.get(id), r = (many ? SMALL : SIZE) / 2;
    const s = sizeOf([`${SIGN[m.change]} ${v.text}`, m.says].filter(Boolean).join("\n")), named = !many || m.change === "changed";
    return { id, up: r + 7, down: r + (named ? s.h + 8 : 3), side: Math.max(r + 7, named ? Math.min(s.w, 230) / 2 + 3 : 0) };
  });
}

/** The box around the centres of nodes: the size of a mark depends on the zoom, and the zoom on this box. */
function boxOf(places) {
  const xs = places.map((p) => p.x), ys = places.map((p) => p.y);
  const [x1, x2, y1, y2] = [Math.min(...xs), Math.max(...xs), Math.min(...ys), Math.max(...ys)];
  return { x1, x2, y1, y2, w: x2 - x1, h: y2 - y1 };
}

const rank = (a, b) => b.degree(false) - a.degree(false) || (a.id() < b.id() ? -1 : 1);  // the most linked first, and the same order whatever was drawn before

export class Graph {
  /** inPage: the canvas is part of a page that scrolls, so the wheel scrolls the page, and nothing lies over the canvas. */
  constructor(root, { onPick, onOpen, onClear, onPoint = () => {}, onRoom = () => {}, onView = () => {}, top = () => 84, inPage = false }) {
    this.inPage = inPage;
    this.root = root;
    this.top = top;  // pixels the title takes over the canvas
    this.onView = onView;  // told when the reader or a button moved or zoomed the view
    this.onRoom = onRoom;  // told how many changes have no name for lack of room
    this.marks = new Map();
    this.only = null;  // the one kind of change that is shown, or null for all
    this.places = new Map();  // where each node was last drawn, by label and key
    this.kinds = [];
    this.fixed = false;  // every node has its place, see keep()
    this.hidden = new Set();
    this.cy = window.cytoscape({ container: root, style: STYLE, minZoom: 0.08, maxZoom: 3, boxSelectionEnabled: false, userZoomingEnabled: !inPage });
    this.cy.on("tap", "node", (e) => onPick(e.target.data()));
    this.cy.on("dbltap", "node", (e) => onOpen(e.target.data()));
    this.cy.on("tap", (e) => { if (e.target === this.cy) onClear(); });
    this.cy.on("tap", "edge.mark", (e) => onPick(e.target.data()));
    this.cy.on("mouseover", "node, edge.mark", (e) => { this.#focus(e.target); onPoint(e.target.id()); });
    this.cy.on("mouseout", "node, edge.mark", () => { this.#focus(this.cy.$(":selected")); onPoint(null); });
    this.cy.on("zoom", () => { this.due ||= requestAnimationFrame(() => { this.due = 0; this.#scale(); }); });
    this.cy.on("free", "node", (e) => this.places.set(e.target.id(), { ...e.target.position() }));
    this.cy.on("dragpan scrollzoom pinchzoom", () => { this.moved = true; this.onView(); });
    this.cy.on("pan", () => { if (this.fixed) this.due ||= requestAnimationFrame(() => { this.due = 0; this.#scale(); }); });  // names of what comes into view
    this.cy.on("viewport", () => this.onView());
    this.watch = new ResizeObserver(() => { if (!root.clientWidth) return;  // off the page for now
      this.cy.resize(); if (!this.moved) (this.framed ? this.frame(this.framed) : this.fit()); });
    this.watch.observe(root);  // the timeline grows once its bars are there
  }

  /** Let go of the canvas and of all that listens to it. */
  destroy() {
    this.watch.disconnect();
    cancelAnimationFrame(this.due);
    this.onView = this.onRoom = () => {};
    this.cy.destroy();
  }

  /** Show the same part as another graph with the same places. */
  follow(other) {
    [this.framed, this.moved] = [other.framed, other.moved];
    const zoom = other.cy.zoom(), pan = other.cy.pan();
    if (zoom !== this.cy.zoom() || pan.x !== this.cy.pan("x") || pan.y !== this.cy.pan("y")) this.cy.viewport({ zoom, pan: { ...pan } });
  }

  #focus(n) {
    this.cy.batch(() => {
      this.cy.elements().removeClass("faded near lit");
      if (!n.length) return;
      const near = n.isEdge() ? n.union(n.connectedNodes()) : n.closedNeighborhood();
      if (this.marks.size) near.addClass("lit");
      this.cy.elements().not(near).addClass("faded");
      near.edges().not(".model, .mark").addClass("near");
    });
  }

  /** Give every node its place for good. From then on only the reader moves the view, and nothing makes room for a change. */
  keep(places) {
    this.fixed = true;
    this.cy.autoungrabify(true);
    this.places = new Map(places);
    if (this.mode === "data") this.cy.elements().remove();
    this.mode = "";
  }

  /** Light up one element and what it is linked to, as the pointer does; null: back to what is picked. */
  point(id) { this.#focus(id ? this.cy.getElementById(id) : this.cy.$(":selected")); }

  /** Draw vertices and edges; marks maps an element's id to its change, see overlay. With marks, the others step back. */
  draw(vertices, edges, marks = new Map()) {
    this.marks = marks;
    this.only = null;
    const links = new Map();
    for (const e of edges) {
      const [a, b] = [idOf(...e.from), idOf(...e.to)];
      links.set(`${e.label}|${a}|${b}`, { group: "edges", classes: this.fixed ? "fine" : "", data: { id: `${e.label}|${a}|${b}`, source: a, target: b, name: e.label } });
    }
    const degree = new Map();
    for (const { data } of links.values()) for (const end of [data.source, data.target]) degree.set(end, (degree.get(end) || 0) + 1);
    const nodes = new Map(vertices.map((v) => {
      const i = this.kinds.indexOf(v.label), id = idOf(v.label, v.key);
      return [id, { group: "nodes", data: { id, label: v.label, key: v.key, text: v.text, color: COLORS[i] || OTHER, shape: SHAPES[Math.max(0, i)] || "octagon",
        size: (18 + Math.min(22, 5 * Math.sqrt(degree.get(id) || 0))) * (this.fixed ? 0.36 : 1),
        ...(this.fixed ? { font: 10, room: 110, minor: vertices.length >= 40 && !(degree.get(id) > 4) } : vertices.length > 60 && degree.get(id) > 4 ? { font: 32, room: 320 } : { font: 11, room: 110 }) } }];  // names of the hubs stay readable from afar
    }));
    for (const [id, e] of links) if (!nodes.has(e.data.source) || !nodes.has(e.data.target)) links.delete(id);
    const first = this.mode !== "data";
    if (first) this.cy.elements().remove();
    this.mode = "data";
    const added = [];
    this.#home();
    this.cy.batch(() => {
      this.cy.elements().filter((x) => !(x.isNode() ? nodes : links).has(x.id())).remove();
      for (const all of [nodes, links]) for (const [id, item] of all) {
        const have = this.cy.getElementById(id);
        if (have.length) have.data(item.data);
        else {
          const at = this.places.get(id);
          this.cy.add(at ? { ...item, position: { ...at } } : item);
          if (all === nodes) added.push(id);
        }
      }
      this.#mark();
      this.#hide();
    });
    if (this.fixed) for (const id of added) if (!this.places.has(id)) { this.places.set(id, spot(id)); this.cy.getElementById(id).position(spot(id)); }
    const fresh = added.filter((id) => !this.places.has(id));
    if (nodes.size && fresh.length > 0.4 * nodes.size) this.tidy();
    else {
      for (const id of fresh) this.#place(this.cy.getElementById(id));
      if (first) this.fit();
    }
    if (!first && !calm) for (const id of added) {
      const n = this.cy.getElementById(id);
      n.style("opacity", 0).animate({ style: { opacity: 1 } }, { duration: 350, complete: () => n.removeStyle("opacity") });
    }
    if (this.marks.size && !this.fixed) this.#spread();
    this.#scale();
    this.#focus(this.cy.$(":selected"));
  }

  /** Every node back to its own place: room made for one set of changes does not move the next. */
  #home() {
    this.cy.batch(() => this.cy.nodes().forEach((n) => { const at = this.places.get(n.id()); if (at) n.position({ ...at }); }));
  }

  #mark() {
    this.cy.elements().removeClass("mark added removed changed was hint quiet beside aside");
    if (!this.marks.size && !this.fixed) return;
    this.cy.elements().forEach((e) => { if (e.data("wide") === undefined) e.data(BLANK); });
    if (!this.marks.size) { this.near = null; return; }
    let near = this.cy.collection();
    for (const [id, m] of this.marks) {
      const e = this.cy.getElementById(id), on = !this.only || m.change === this.only;
      if (!e.length || (m.hint && !on)) continue;
      e.addClass(`mark ${m.change}${m.was ? " was" : ""}${m.hint ? " hint" : ""}${on ? "" : " aside"}`);
      const name = e.isNode() ? e.data("text") : e.data("name");  // side by side: the name and the value of that side, on one line
      e.data({ ink: INK, level: 30, called: m.hint ? name : `${SIGN[m.change]} ${name}`,
        said: m.hint ? [name, m.says === name ? "" : m.says].filter(Boolean).join(" ") : [`${SIGN[m.change]} ${name}`, m.says].filter(Boolean).join("\n") });
      if (on) near = near.union(e.isNode() ? e.closedNeighborhood() : e.union(e.connectedNodes()));
    }
    if (![...this.marks.values()].some((m) => m.hint)) {
      this.cy.elements().not(".mark").addClass("quiet");
      near.not(".mark").removeClass("quiet").addClass("beside");
    }
    this.near = near;
  }

  /** The first few changed elements in words, for the text that stands for the canvas. */
  spoken() {
    const all = this.cy.elements(".changed").not(".was"), what = all.slice(0, 5).map((e) => e.data("said").replace("\n", ", "));
    return all.length ? ` ${t("explore.spoken", { what: what.join("; "), more: all.length > 5 ? t("explore.spoken_more", { n: all.length - 5 }) : "" })}` : "";
  }

  /** Leave only one kind of change, or all with null. */
  isolate(kind) {
    this.only = kind;
    this.cy.batch(() => this.#mark());
    if (this.fixed) this.#scale(); else this.frame();
  }

  /** Graph units in a pixel, within limits. */
  #unit() { return Math.min(12, Math.max(0.75, 1 / this.cy.zoom())); }
  #many() { return this.cy.nodes(".mark").not(".aside").length > 60; }

  /** Move changes, and what they are linked to, off each other: they are drawn larger than the layout knows. The rest stays where it is. */
  #spread() {
    this.#home();
    const k = this.#unit(), many = this.#many(), all = this.near.union(this.cy.nodes(".mark")).nodes().not(".aside").map((n) => ({ n, ...n.position(), r: n.hasClass("mark") ? (across(n, many) / 2 + (many ? 5 : 12)) * k : n.data("size") / 2 + 3 }));
    let moved = false;
    for (let round = 0; round < 40; round++) {
      let calm = true;
      for (let i = 0; i < all.length; i++) for (let j = i + 1; j < all.length; j++) {
        const a = all[i], b = all[j], dx = b.x - a.x, dy = b.y - a.y, far = Math.hypot(dx, dy), lap = a.r + b.r - far;
        if (lap <= 0.5) continue;
        const [ux, uy] = far > 0.01 ? [dx / far, dy / far] : [1, 0], part = a.r / (a.r + b.r);  // the smaller one gives way
        a.x -= ux * lap * (1 - part) * 0.5; a.y -= uy * lap * (1 - part) * 0.5; b.x += ux * lap * part * 0.5; b.y += uy * lap * part * 0.5;
        calm = false; moved = true;
      }
      if (calm) break;
    }
    if (moved) this.cy.batch(() => { for (const { n, x, y } of all) n.position({ x, y }); });
    return moved;
  }

  /** Keep the changes as large on the screen at every zoom, and give names to those that have room for one. */
  #scale() {
    if (this.mode !== "data") return;
    if (!this.marks.size && !this.fixed) return;
    const k = this.#unit(), many = this.#many();
    const shown = (e) => !e.hasClass("aside") && e.style("display") !== "none", list = this.cy.elements(".mark").filter(shown);
    const taken = [], put = [], hits = (b, self, over) => taken.some((o) => o.of !== self && !(over && o.added) && b.x1 < o.x2 && b.x2 > o.x1 && b.y1 < o.y2 && b.y2 > o.y1);
    const big = (e) => across(e, many) * k;
    for (const n of list.nodes()) { const p = n.position(), r = big(n) / 2 + 2 * k; taken.push({ of: n.id(), added: n.hasClass("added"), x1: p.x - r, x2: p.x + r, y1: p.y - r, y2: p.y + r }); }
    const view = this.cy.extent(), inside = (b) => b.x1 >= view.x1 && b.x2 <= view.x2 && b.y1 >= view.y1 && b.y2 <= view.y2;
    let left = 0;
    const name = (e, texts, places, plain = false) => {
      const p = e.isNode() ? e.position() : e.source().position(), seen = inside({ x1: p.x, x2: p.x, y1: p.y, y2: p.y });  // the first text that fits at the first place that is free
      for (const text of texts) {
        const s = sizeOf(text), w = s.w * k, h = s.h * k;
        for (const at of places(w, h)) if (!hits(at, e.id()) && (inside(at) || !seen)) { taken.push({ ...at, of: null }); return { shown: text, ...at.data }; }
      }
      if (e.isNode() && !plain && (e.hasClass("changed") || e.degree(false) > 6)) {  // a changed node and a hub keep their names, over an added node if need be
        const text = e.data("called") || e.data("text"), s = sizeOf(text), at = places(s.w * k, s.h * k).find((p) => !hits(p, e.id(), true));
        if (at) { taken.push({ ...at, of: null }); return { shown: text, ...at.data }; }
      }
      return { shown: "" };
    };
    for (const e of this.cy.elements(".aside")) put.push([e, { size: 14 * k, ring: 2 * k, wide: 1.5 * k, gap: k }]);
    for (const kind of ORDER) for (const e of [...list.nodes(`.${kind}`).sort(rank), ...list.edges(`.${kind}`)]) {  // the most linked first
      const said = e.data("said"), hint = e.hasClass("hint"), base = { font: (hint ? 11 : 12) * k, room: 230 * k, gap: 2 * k };
      if (e.isEdge()) {
        if (kind !== "changed") { put.push([e, { wide: 2.4 * k }]); continue; }
        const [a, b] = [e.source().position(), e.target().position()], x = (a.x + b.x) / 2, y = (a.y + b.y) / 2;
        const at = name(e, [said], (w, h) => [{ x1: x - w / 2, x2: x + w / 2, y1: y - h / 2, y2: y + h / 2 }]);
        if (!at.shown) left++;
        put.push([e, { ...base, wide: (hint ? 1.6 : 2.4) * k, ...at }]);
        continue;
      }
      const { x, y } = e.position(), size = big(e), r = size / 2 + 5 * k;
      const free = { down: "bottom", along: "center", mx: 0, my: 5 * k, justify: "center" };
      const under = (w, h, by) => ({ x1: x - w / 2 + by, x2: x + w / 2 + by, y1: y + r, y2: y + r + h, data: { ...free, mx: by } });
      const over = (w, h, by) => ({ x1: x - w / 2 + by, x2: x + w / 2 + by, y1: y - r - h - 5 * k, y2: y - r - 5 * k, data: { ...free, down: "top", mx: by, my: -9 * k } });
      const at = name(e, said === e.data("called") ? [said] : [said, e.data("called")], (w, h) => [under(w, h, 0),
        { x1: x + r + 6 * k, x2: x + r + 6 * k + w, y1: y - h / 2, y2: y + h / 2, data: { down: "center", along: "right", mx: 9 * k, my: 0, justify: "left" } },
        { x1: x - r - w, x2: x - r, y1: y - h / 2, y2: y + h / 2, data: { down: "center", along: "left", mx: -5 * k, my: 0, justify: "right" } },
        over(w, h, 0), under(w, h, -w / 3), under(w, h, w / 3), over(w, h, -w / 3), over(w, h, w / 3)]);
      if (!at.shown) left++;
      put.push([e, { ...base, ...free, size, ring: (hint ? 2 : many ? 2.5 : 4) * k, ...at }]);
    }
    for (const n of this.cy.nodes(".beside").filter(shown).sort(rank)) {  // what a change is linked to, where there is room
      const { x, y } = n.position(), r = n.data("size") / 2 + 4;
      const at = name(n, [n.data("text")], (w, h) => [{ x1: x - w / 2, x2: x + w / 2, y1: y + r, y2: y + r + h }]);
      put.push([n, { font: 11 * k, room: 150 * k, ...at }]);
    }
    if (this.fixed) this.#names(k, name);
    this.cy.batch(() => { for (const [e, data] of put) e.data(data); });
    this.onRoom(left);
  }

  /** The names of what did not change: of the hubs, and of every node in view once the reader has zoomed in. As large on the screen at every zoom. */
  #names(k, name) {
    const near = this.cy.zoom() >= 1.6, view = this.cy.extent();
    const plain = this.cy.nodes().not(".mark, .quiet, .beside").filter((n) => n.style("display") !== "none").sort(rank);
    let room = 400;  // names tried, so that a large graph still zooms smoothly
    this.cy.batch(() => {
      this.cy.nodes().removeClass("named unnamed");
      for (const n of plain) {
        const { x, y } = n.position(), r = n.data("size") / 2, seen = x > view.x1 && x < view.x2 && y > view.y1 && y < view.y2;
        const at = seen && (near || !n.data("minor")) && room-- > 0 ? name(n, [n.data("text")], (w, h) => [
          { x1: x - w / 2, x2: x + w / 2, y1: y + r + 2 * k, y2: y + r + 2 * k + h, data: { my: 3 * k } }, { x1: x - w / 2, x2: x + w / 2, y1: y - r - h - 2 * k, y2: y - r - 2 * k, data: { my: -2 * r - h - k } }], true) : { shown: "" };
        n.addClass(at.shown ? "named" : "unnamed");
        n.data({ font: 11 * k, room: 150 * k, ...at });
      }
    });
  }

  /** Put a new node at a free place near its neighbours, and leave the others alone. */
  #place(n) {
    const near = n.neighborhood("node").filter((m) => this.places.has(m.id()));
    const all = [...this.places.values()], box = near.length ? null : this.cy.nodes().not(n).boundingBox();
    const c = near.length ? near.reduce((s, m) => ({ x: s.x + m.position("x") / near.length, y: s.y + m.position("y") / near.length }), { x: 0, y: 0 })
      : { x: (box.x1 + box.x2) / 2, y: box.y2 + 40 };
    let best = null;
    for (let ring = 1; ring < 6; ring++) for (let k = 0; k < 12; k++) {
      const a = (k + ring / 2) * Math.PI / 6, p = { x: c.x + 45 * ring * Math.cos(a), y: c.y + 45 * ring * Math.sin(a) };
      const room = Math.min(60, ...all.map((q) => Math.hypot(p.x - q.x, p.y - q.y))) - 4 * ring;
      if (!best || room > best.room) best = { ...p, room };
    }
    n.position({ x: best.x, y: best.y });
    this.places.set(n.id(), { x: best.x, y: best.y });
  }

  tidy() {
    if (this.mode === "model") { this.#layers(); return; }
    this.cy.nodes().removeStyle("opacity");
    const shown = this.cy.elements().filter((e) => e.style("display") !== "none");
    // start from a circle, not from random places: the same graph is then drawn the same way every time
    shown.nodes().layout({ name: "circle", animate: false }).run();
    const lone = shown.nodes().filter((n) => !n.connectedEdges().intersection(shown).length), linked = shown.not(lone);
    linked.layout({ name: "cose", animate: false, randomize: false, nodeRepulsion: () => 14000, idealEdgeLength: () => 62, edgeElasticity: () => 90,
      gravity: 0.6, numIter: 900, componentSpacing: 60, nodeDimensionsIncludeLabels: linked.nodes().length <= 60, padding: 50, fit: false }).run();
    const b = linked.length ? linked.nodes().boundingBox({ includeLabels: false }) : { x1: 0, x2: 700, y1: 0, y2: -70, w: 700, h: 0 };
    // names run sideways, so a wide canvas is filled by widening the drawing
    const wide = linked.length ? Math.min(1.8, Math.max(1, (this.cy.width() / Math.max(1, this.cy.height() - 144)) * (b.h / Math.max(1, b.w)))) : 1;
    linked.nodes().positions((n) => ({ x: b.x1 + (n.position("x") - b.x1) * wide, y: n.position("y") }));
    const across = Math.max(1, Math.min(lone.length, Math.floor((b.w * wide) / 80) + 1)), step = across > 1 ? Math.max(80, (b.w * wide) / (across - 1)) : 0;
    lone.positions((n, i) => ({ x: b.x1 + (i % across) * step, y: b.y2 + 70 + 60 * Math.floor(i / across) }));  // nodes without a link: rows below
    this.cy.nodes().forEach((n) => { this.places.set(n.id(), { ...n.position() }); });
    if (this.marks.size) this.frame(); else this.fit();
  }

  /** The ontology: a box per vertex label and a link per edge label, dashed when the role has no grant. */
  drawModel(labels) {
    this.mode = "model";
    this.marks = new Map();
    this.cy.elements().remove();
    for (const l of labels.filter((x) => x.kind === "vertex")) {
      const on = l.visible !== null, i = this.kinds.indexOf(l.label);
      this.cy.add({ group: "nodes", classes: `model${on ? "" : " denied"}`,
        data: { id: l.label, label: l.label, model: true, text: on ? `${l.label}\n${l.visible.toLocaleString("en-US")}` : `${l.label}\n🔒`, color: COLORS[i] || OTHER, shape: "round-rectangle", size: 50, font: 13, room: 140 } });
    }
    for (const l of labels.filter((x) => x.kind === "edge")) {
      if (this.cy.getElementById(l.from).length && this.cy.getElementById(l.to).length) {
        this.cy.add({ group: "edges", classes: `model${l.visible === null ? " denied" : ""}`,
          data: { id: `e:${l.label}`, source: l.from, target: l.to, name: l.visible === null ? `🔒 ${l.label}` : `${l.label}\n${l.visible.toLocaleString("en-US")}` } });
      }
    }
    this.#layers();
  }

  #layers() {
    this.cy.layout({ name: "breadthfirst", directed: true, animate: false, spacingFactor: 1.25, avoidOverlap: true, fit: false,
      transform: (n, p) => ({ x: p.y * 1.7, y: p.x * 0.62 }) }).run();
    this.fit();
  }

  #hide() {
    this.cy.nodes().forEach((n) => { n.style("display", this.hidden.has(n.data("label")) ? "none" : "element"); });
  }
  toggle(label) {
    if (!this.hidden.delete(label)) this.hidden.add(label);
    if (this.mode === "data") this.cy.batch(() => this.#hide());
    this.#scale();
  }

  /** Select a node, or none, and bring it into view when it is outside. */
  select(id) {
    this.cy.$(":selected").unselect();
    const n = id ? this.cy.getElementById(id) : this.cy.collection();
    n.select();
    this.#focus(n);
    const at = n.length ? n.renderedPosition() : null;
    if (at && (at.x < 30 || at.y < 30 || at.x > this.cy.width() - 30 || at.y > this.cy.height() - 30)) {
      this.moved = true;
      this.cy.animate({ center: { eles: n }, zoom: Math.max(this.cy.zoom(), 0.9) }, { duration: calm ? 0 : 250 });
    }
    return n.length > 0;
  }
  has(id) { return this.cy.getElementById(id).length > 0; }
  zoom(by) {
    this.moved = true;
    const at = { x: this.cy.width() / 2, y: this.cy.height() / 2 };
    this.cy.zoom({ level: this.cy.zoom() * by, renderedPosition: at });
  }
  /** Show the whole graph. */
  fit() {
    this.framed = false;
    if (this.fixed) this.#show({ x1: 0, x2: BOX.w, y1: 0, y2: BOX.h, ...BOX }, 0, 3, [6, 6, 6]);  // all the places, also those that are empty now
    else this.#view(this.cy.nodes(), 0);
  }
  /** The ids of the changes and of what they are linked to. */
  around() { return this.near ? this.near.nodes().map((n) => n.id()) : []; }
  /** Show the changes and what they are linked to; the whole graph when nothing changed. ids: other nodes, on a graph with fixed places. */
  frame(ids) {
    if (this.fixed) {
      const at = (Array.isArray(ids) ? ids : this.around()).map((id) => this.places.get(id)).filter(Boolean);
      if (!at.length) { this.fit(); return; }
      this.framed = Array.isArray(ids) ? ids : this.around();
      this.#show(boxOf(at), 44, 2.5, [24, 32, 36]);
      return;
    }
    if (!this.marks.size || !this.near?.nodes().length) { this.fit(); return; }
    this.framed = true;
    this.#view(this.near.nodes(), 44);
    if (this.#spread()) this.#view(this.near.nodes(), 44);
  }
  #view(nodes, room) {  // room: pixels kept free for names, whose size does not follow the zoom
    const shown = nodes.filter((n) => n.style("display") !== "none");
    if (shown.length) this.#show(room ? boxOf(shown.map((n) => n.position())) : shown.boundingBox(), room, room ? 1.1 : 1.35, this.inPage ? [24, 32, 36] : [this.top(), 40, 60]);  // the title and the legend lie over the canvas
  }
  #show(b, room, most, [top, side, bottom]) {
    this.moved = false;
    const [w, h] = [this.cy.width() - 2 * (side + room), this.cy.height() - top - bottom - 1.5 * room];
    const zoom = Math.max(this.cy.minZoom(), Math.min(most, w / Math.max(1, b.w), h / Math.max(1, b.h)));
    this.cy.viewport({ zoom, pan: { x: side + room + w / 2 - (zoom * (b.x1 + b.x2)) / 2, y: top + room / 2 + h / 2 - (zoom * (b.y1 + b.y2)) / 2 } });
    this.onView();
    this.#scale();
  }
}
