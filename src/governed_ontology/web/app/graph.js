// The graph canvas: one Cytoscape instance that keeps every node where it was when the role or the time changes,
// so that what differs between two views is what appears and disappears.
import { COLORS, OTHER, SHAPES } from "./dom.js";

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
  { selector: "node.removed", style: {
    "background-opacity": 0.08, "border-width": 2, "border-style": "dashed", "border-color": "#b42318", color: "#b42318" } },
  { selector: "node.added", style: { "border-width": 4, "border-color": "#2f7d4f" } },
  { selector: "node.changed", style: { "border-width": 4, "border-style": "double", "border-color": "#c98a00" } },
  { selector: "edge.added", style: { width: 2.4, "line-color": "#2f7d4f", "target-arrow-color": "#2f7d4f" } },
  { selector: "edge.removed", style: { "line-style": "dashed", "line-color": "#d98a82", "target-arrow-color": "#d98a82" } },
  { selector: "edge.changed", style: { width: 2.4, "line-color": "#c98a00", "target-arrow-color": "#c98a00" } },
  { selector: ".quiet", style: { opacity: 0.32 } },
  { selector: "node.loud", style: { width: 36, height: 36, "font-size": 26, "text-max-width": 260, "min-zoomed-font-size": 5, "border-width": 7 } },
  { selector: "edge.loud", style: { width: 4 } },
  { selector: ".faded", style: { opacity: 0.3 } },
  { selector: "edge.near", style: {
    label: "data(name)", "font-size": 9, color: "#4c5653", "text-rotation": "autorotate", "text-background-color": "#fff", "text-background-opacity": 0.9,
    "text-background-padding": 2, "line-color": "#1f6f78", "target-arrow-color": "#1f6f78", width: 2, "min-zoomed-font-size": 7 } },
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

/** What to draw to show the changes D on the graph G: also what is gone, and a mark for each change. */
export function overlay(g, d) {
  const vertices = [...g.vertices], edges = [...g.edges], marks = new Map(), have = new Set(vertices.map((v) => idOf(v.label, v.key)));
  for (const c of d.changes.filter((x) => x.kind === "vertex")) {
    const id = idOf(c.label, c.key);
    if (!have.has(id)) { vertices.push({ label: c.label, key: c.key, text: textOf(c), properties: c.properties || {} }); have.add(id); }
    marks.set(id, c.change);
  }
  const need = ([label, key]) => {  // a sample may leave out the end of a changed link, and a link needs both to be drawn
    if (!have.has(idOf(label, key))) { vertices.push({ label, key, text: key, properties: {} }); have.add(idOf(label, key)); }
  };
  for (const c of d.changes.filter((x) => x.kind === "edge")) {
    for (const end of [c.from, c.to, c.was_from, c.was_to]) if (end) need(end);
    edges.push({ label: c.label, from: c.from, to: c.to });
    marks.set(`${c.label}|${idOf(...c.from)}|${idOf(...c.to)}`, c.change);
    if (c.was_from) {
      edges.push({ label: c.label, from: c.was_from, to: c.was_to });
      marks.set(`${c.label}|${idOf(...c.was_from)}|${idOf(...c.was_to)}`, "removed");
    }
  }
  return { vertices, edges, marks };
}

export class Graph {
  /** inPage: the canvas is part of a page that scrolls, so the wheel scrolls the page, and nothing lies over the canvas. */
  constructor(root, { onPick, onOpen, onClear, inPage = false }) {
    this.inPage = inPage;
    this.places = new Map();  // where each node was last drawn, by label and key
    this.kinds = [];
    this.hidden = new Set();
    this.cy = window.cytoscape({ container: root, style: STYLE, minZoom: 0.15, maxZoom: 3, boxSelectionEnabled: false, userZoomingEnabled: !inPage });
    this.cy.on("tap", "node", (e) => onPick(e.target.data()));
    this.cy.on("dbltap", "node", (e) => onOpen(e.target.data()));
    this.cy.on("tap", (e) => { if (e.target === this.cy) onClear(); });
    this.cy.on("mouseover", "node", (e) => this.#focus(e.target));
    this.cy.on("mouseout", "node", () => this.#focus(this.cy.$("node:selected")));
    this.cy.on("free", "node", (e) => this.places.set(e.target.id(), { ...e.target.position() }));
    this.cy.on("dragpan scrollzoom pinchzoom", () => { this.moved = true; });
    new ResizeObserver(() => { this.cy.resize(); if (!this.moved) this.fit(); }).observe(root);  // the timeline grows once its bars are there
  }

  #focus(n) {
    this.cy.batch(() => {
      this.cy.elements().removeClass("faded near");
      if (!n.length) return;
      const near = n.closedNeighborhood();
      this.cy.elements().not(near).addClass("faded");
      near.edges().not(".model").addClass("near");
    });
  }

  /** Draw vertices and edges; marks maps an element's id to added, removed or changed. quiet: the others step back. */
  draw(vertices, edges, marks = new Map(), quiet = false) {
    const links = new Map();
    for (const e of edges) {
      const [a, b] = [idOf(...e.from), idOf(...e.to)];
      links.set(`${e.label}|${a}|${b}`, { group: "edges", data: { id: `${e.label}|${a}|${b}`, source: a, target: b, name: e.label } });
    }
    const degree = new Map();
    for (const { data } of links.values()) for (const end of [data.source, data.target]) degree.set(end, (degree.get(end) || 0) + 1);
    const nodes = new Map(vertices.map((v) => {
      const i = this.kinds.indexOf(v.label), id = idOf(v.label, v.key);
      return [id, { group: "nodes", data: { id, label: v.label, key: v.key, text: v.text, color: COLORS[i] || OTHER, shape: SHAPES[Math.max(0, i)] || "octagon",
        size: 18 + Math.min(22, 5 * Math.sqrt(degree.get(id) || 0)),
        ...(vertices.length > 60 && degree.get(id) > 4 ? { font: 32, room: 320 } : { font: 11, room: 110 }) } }];  // names of the hubs stay readable from afar
    }));
    for (const [id, e] of links) if (!nodes.has(e.data.source) || !nodes.has(e.data.target)) links.delete(id);
    const first = this.mode !== "data";
    if (first) this.cy.elements().remove();
    this.mode = "data";
    const added = [];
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
      this.cy.elements().removeClass("added removed changed quiet loud");
      for (const [id, cls] of marks) this.cy.getElementById(id).addClass(cls);
      if (quiet) this.cy.elements().filter((x) => !marks.has(x.id())).addClass("quiet");
      if (quiet) for (const id of marks.keys()) this.cy.getElementById(id).addClass("loud");
      this.#hide();
    });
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
    this.#focus(this.cy.$("node:selected"));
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
    this.fit();
  }

  /** The ontology: a box per vertex label and a link per edge label, dashed when the role has no grant. */
  drawModel(labels) {
    this.mode = "model";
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
  fit() {
    this.moved = false;
    const shown = this.cy.nodes().filter((n) => n.style("display") !== "none");
    if (!shown.length) return;
    const b = shown.boundingBox(), [top, side, bottom] = this.inPage ? [24, 32, 36] : [84, 40, 60];  // the title and the legend lie over the canvas
    const [w, h] = [this.cy.width() - 2 * side, this.cy.height() - top - bottom];
    const zoom = Math.max(this.cy.minZoom(), Math.min(1.35, w / b.w, h / b.h));
    this.cy.viewport({ zoom, pan: { x: side + w / 2 - (zoom * (b.x1 + b.x2)) / 2, y: top + h / 2 - (zoom * (b.y1 + b.y2)) / 2 } });
  }
}
