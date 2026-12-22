// Explore: the graph as one role sees it at one instant, or the difference between two instants.
import { api } from "./api.js";
import { el, fail, full, icon, muted, shapeIcon, show, tag } from "./dom.js";
import { Graph, idOf } from "./graph.js";
import { t } from "./strings.js";

let graph, root, parts, ctx, drawn = "", current = null, extra = { vertices: [], edges: [] };

function build() {
  const button = (name, ic, act) => el("button", { onclick: act, title: t(`explore.${name}`), "aria-label": t(`explore.${name}`) }, icon(ic));
  parts = {
    cy: el("div", { id: "cy", role: "img" }), title: el("h1", {}), sub: el("div", { class: "muted", id: "counts" }), legend: el("div", { id: "legend" }),
    side: el("aside", { id: "side", "aria-live": "polite" }), empty: el("div", { id: "empty", hidden: true }), diff: el("div", { id: "diff" }),
    mode: el("div", { class: "seg", role: "group", "aria-label": t("explore.mode") }, ["data", "model"].map((m) =>
      el("button", { "data-mode": m, onclick: () => ctx.set({ mode: m === "model" ? m : null, node: null }) }, t(`explore.${m}`)))),
  };
  root = el("div", { class: "explore" }, el("div", { id: "canvas" }, parts.cy,
    el("div", { class: "over head" }, parts.title, parts.sub, parts.diff), el("div", { class: "over tools" }, parts.mode,
      el("div", { class: "seg" }, button("zoom_in", "plus", () => graph.zoom(1.3)), button("zoom_out", "minus", () => graph.zoom(1 / 1.3)),
        el("button", { onclick: () => graph.fit() }, t("explore.fit")), el("button", { onclick: () => graph.tidy() }, t("explore.tidy")))),
    parts.legend, parts.empty), parts.side);
}

export const explore = {
  timeline: true,
  mount(main) {
    if (!root) build();
    main.replaceChildren(root);
    graph ||= new Graph(parts.cy, { onPick: (d) => ctx.set({ node: d.id }), onOpen: (d) => !d.model && expand(d.id), onClear: () => ctx.state.node && ctx.set({ node: null }) });
    window.explore = graph;  // for tests and the curious
  },
  async show(c) {
    ctx = c;
    const { state, role, stops } = c, model = state.mode === "model";
    for (const b of parts.mode.children) b.classList.toggle("on", (b.dataset.mode === "model") === model);
    const when = [t(state.at ? "explore.title_at" : "explore.title_now", { role: c.who, at: full(state.at) }),
      state.known ? t("explore.title_known", { known: full(state.known) }) : ""];
    parts.title.textContent = when.join("");
    parts.cy.setAttribute("aria-label", t("explore.graph_label", { role: c.who }));
    const view = [role, state.at, state.known, state.from, model].join();
    if (view !== drawn) {
      root.classList.add("busy");
      try {
        const [o, g, d] = await Promise.all([c.overview(), model ? null : api.graph(role, state.at, state.known),
          state.from && !model ? changesOf(c, stops) : null]);
        if (!c.current()) return;
        current = { o, g, d };
        extra = { vertices: [], edges: [] };
        graph.kinds = o.labels.filter((l) => l.kind === "vertex").map((l) => l.label);
        paint(model);
        drawn = view;
      } catch (e) {
        if (!c.current()) return;
        drawn = "";
        root.classList.remove("busy");
        parts.side.replaceChildren(fail(e));
        return;
      }
    }
    root.classList.remove("busy");
    await side();
  },
};

async function changesOf(c, stops) {
  const at = c.state.at || stops[stops.length - 1].at;
  if (at === c.state.from) return null;
  const [a, b] = Date.parse(c.state.from) < Date.parse(at) ? [c.state.from, at] : [at, c.state.from];
  return api.changes(c.role, a, b);
}

const textOf = (c) => c.text || (c.properties?.id !== undefined ? `#${c.properties.id}` : c.key);

function paint(model) {
  const { o, g, d } = current;
  parts.diff.replaceChildren();
  if (model) {
    graph.drawModel(o.labels);
    parts.sub.textContent = t("explore.model_hint");
    parts.empty.hidden = true;
    legend(o, false);
    return;
  }
  const vertices = [...g.graph.vertices, ...extra.vertices], edges = [...g.graph.edges, ...extra.edges], marks = new Map();
  if (d) {
    const have = new Set(vertices.map((v) => idOf(v.label, v.key)));
    for (const c of d.changes.filter((x) => x.kind === "vertex")) {
      const id = idOf(c.label, c.key);
      if (!have.has(id)) { vertices.push({ label: c.label, key: c.key, text: textOf(c), properties: c.properties || {} }); have.add(id); }
      marks.set(id, c.change);
    }
    for (const c of d.changes.filter((x) => x.kind === "edge")) {
      edges.push({ label: c.label, from: c.from, to: c.to });
      marks.set(`${c.label}|${idOf(...c.from)}|${idOf(...c.to)}`, c.change);
      if (c.was_from) {
        edges.push({ label: c.label, from: c.was_from, to: c.was_to });
        marks.set(`${c.label}|${idOf(...c.was_from)}|${idOf(...c.was_to)}`, "removed");
      }
    }
    const count = (k) => Object.values(d.labels).filter((l) => l.kind === "vertex").reduce((s, l) => s + l[k], 0);
    parts.diff.replaceChildren(el("span", { class: "muted" }, t("explore.since", { from: full(ctx.state.from) }), ": "),
      ...[["added", "+"], ["removed", "−"], ["changed", "~"]].map(([k, sign]) => el("span", { class: `mark ${k}` }, `${sign} ${count(k)} ${t(`explore.${k}`)} `)),
      d.truncated ? muted(t("explore.more_changes")) : "",
      d.not_compared.length ? muted(t("explore.not_compared", { labels: d.not_compared.join(", ") })) : "");
  }
  graph.draw(vertices, edges, marks);
  const say = [t("explore.counts", { v: g.graph.vertices.length, e: g.graph.edges.length })];
  if (g.graph.truncated.length) say.push(t("explore.sampled", { labels: g.graph.truncated.join(", ") }));
  parts.sub.replaceChildren(say.join(". "), g.warning ? el("div", { class: "err" }, g.warning) : "");
  parts.empty.hidden = vertices.length > 0;
  if (!vertices.length) parts.empty.replaceChildren(el("b", {}, t("explore.empty", { role: ctx.who })), muted(t(o.labels.every((l) => l.visible === null) ? "explore.empty_grant" : "explore.empty_help")));
  legend(o, true);
}

function legend(o, canHide) {
  const vs = o.labels.filter((l) => l.kind === "vertex");
  parts.legend.replaceChildren(...vs.map((l, i) => {
    if (l.visible === null) return el("span", { class: "chip off" }, icon("lock"), t("explore.denied", { label: l.label }));
    if (!canHide) return el("span", { class: "chip" }, shapeIcon(i), l.label);
    const b = el("button", { class: "chip", "aria-pressed": String(!graph.hidden.has(l.label)), title: t("explore.hide", { label: l.label }),
      onclick: () => { graph.toggle(l.label); legend(o, true); } }, shapeIcon(i, !graph.hidden.has(l.label)), l.label);
    return b;
  }));
}

async function side() {
  const { state } = ctx, { o } = current;
  if (!state.node) {
    graph.select(null);
    parts.side.replaceChildren(...summary(o));
    return;
  }
  if (state.mode === "model") {
    graph.select(state.node);
    const l = o.labels.find((x) => x.label === state.node);
    parts.side.replaceChildren(...(l ? labelCard(l) : summary(o)));
    return;
  }
  const cut = state.node.indexOf("|"), label = state.node.slice(0, cut), key = state.node.slice(cut + 1);
  if (!graph.has(state.node)) await expand(state.node, true).catch(() => {});  // a search result outside the sample
  if (!ctx.current()) return;
  graph.select(state.node);
  try {
    const n = await api.node(ctx.role, state.at, state.known, label, key);
    if (ctx.current() && ctx.state.node === state.node) parts.side.replaceChildren(...nodeCard(o, label, key, n));
  } catch (e) { if (ctx.current()) parts.side.replaceChildren(closer(), fail(e)); }
}

const closer = () => el("button", { class: "close", "aria-label": t("node.close"), title: t("node.close"), onclick: () => ctx.set({ node: null }) }, icon("close"));
const line = (k, v) => el("div", { class: "line" }, el("span", {}, k), el("b", {}, v));

function summary(o) {
  const vs = o.labels.filter((l) => l.kind === "vertex"), es = o.labels.filter((l) => l.kind === "edge"), read = o.labels.filter((l) => l.visible !== null);
  const list = (ls) => ls.map((l) => el("button", { class: `line pick${l.visible === null ? " off" : ""}`, onclick: () => ctx.set({ mode: "model", node: l.kind === "vertex" ? l.label : l.from }) },
    el("span", {}, l.kind === "vertex" ? shapeIcon(vs.indexOf(l), l.visible !== null) : "", l.label), l.visible === null ? el("span", { class: "muted" }, icon("lock"), t("explore.locked")) : el("b", {}, l.visible.toLocaleString("en-US"))));
  return [el("h2", {}, t("explore.summary")), muted(t("explore.rules", { n: read.length, all: o.labels.length })),
    ctx.session.bypasses_rls && !ctx.role ? el("div", { class: "why" }, t("app.everything")) : "",
    ...list(vs), el("h3", {}, t("explore.links")), ...list(es), el("h3", {}, t("explore.last_load")),
    line(o.last_load ? full(o.last_load.as_of) : t("app.none"), ""), line(t("explore.applied"), o.applied_version ? `v${o.applied_version}` : t("app.none")),
    el("p", { class: "muted" }, t("explore.hint"))].filter(Boolean);
}

function grantOf(l) {
  const role = ctx.who;
  if (l.readers.includes(role)) return t("node.grant", { via: role, label: l.label });
  const via = l.granted_through;
  return via.length ? t("node.grant_member", { role, via: via.join(", "), label: l.label }) : null;
}

function reasons(o, l, v) {
  if (o.bypasses_rls) return [t("node.bypass", { role: ctx.who })];
  const out = [grantOf(l)], r = l.row_rule;
  if (!r) out.push(t("node.rule_none"));
  else if (r.from_edge) out.push(v.group ? t("node.rule_edge", { edge: r.from_edge, role: ctx.who, needed: v.group }) : t("node.rule_edge_open", { edge: r.from_edge }));
  else {
    const value = v.properties[r.column] ?? v.group;
    out.push(value === null || value === undefined ? t("node.rule_open", { column: r.column })
      : t("node.rule", { column: r.column, value, role: ctx.who, needed: r.role.replace("{value}", value) }));
  }
  if (ctx.state.at || ctx.state.known) out.push(t("node.past"));
  return out.filter(Boolean);
}

function nodeCard(o, label, key, n) {
  const l = o.labels.find((x) => x.label === label), i = graph.kinds.indexOf(label), v = n.vertex, head = [closer()];
  if (v) {
    head.push(el("h2", {}, shapeIcon(i), v.text), muted(t("node.key", { label, key })), el("h3", {}, t("node.why")),
      el("div", { class: "why" }, reasons(o, l, v).map((r) => el("div", {}, r))),
      el("h3", {}, t("node.properties")), ...Object.entries(v.properties).map(([k, x]) => line(k, show(x))));
  } else head.push(el("h2", {}, shapeIcon(i, false), label), muted(t("node.key", { label, key })), el("div", { class: "why" }, t("node.gone", { role: ctx.who })));
  const near = {};
  for (const e of [...current.g.graph.edges, ...extra.edges]) {
    const other = e.from[0] === label && e.from[1] === key ? e.to : e.to[0] === label && e.to[1] === key ? e.from : null;
    if (other) (near[e.label] ||= new Set()).add(other.join("|"));
  }
  if (v) head.push(el("h3", {}, t("node.connected")), ...Object.entries(near).map(([k, s]) => line(k, s.size)),
    el("button", { onclick: () => expand(idOf(label, key)), id: "expand" }, t("node.expand")));
  head.push(el("h3", {}, t("node.history")), ...story(n.history));
  return head;
}

function story(h) {
  if (!h) return [muted(t("node.history_absent"))];
  const kind = { added: "ok", removed: "bad", changed: "warn" };
  return [...h.events.map((e) => el("div", { class: "event" }, el("div", { class: "line" }, el("span", {}, full(e.at)), tag(t(`node.${e.change}`), kind[e.change])),
    Object.entries(e.fields || {}).map(([k, [a, b]]) => el("div", { class: "small" }, `${k}: `, el("s", {}, show(a)), " ", el("b", {}, show(b)))))),
  h.events.length ? "" : muted(t("node.history_none")), h.partial ? muted(t("node.history_partial")) : "", h.events.length ? el("p", { class: "muted small" }, t("node.entered")) : ""];
}

function labelCard(l) {
  const r = l.row_rule, role = ctx.who;
  const rows = !r ? t("label.rows_all") : r.from_edge ? t("label.rows_edge", { edge: r.from_edge }) : t("label.rows_column", { column: r.column, role: r.role });
  return [closer(), el("h2", {}, shapeIcon(graph.kinds.indexOf(l.label), l.visible !== null), l.label), muted(t("label.vertex")),
    l.inferred ? tag(t("label.inferred"), "info") : "", el("p", {}, l.description || ""), el("h3", {}, t("label.visible", { role })),
    l.visible === null ? el("div", { class: "why" }, icon("lock"), " ", t("label.none", { role })) : el("div", { class: "big" }, l.visible.toLocaleString("en-US")),
    l.readers.length ? el("h3", {}, t("label.readers")) : "", el("div", {}, l.readers.map((x) => tag(x))), el("h3", {}, t("label.rows")), el("div", {}, rows),
    el("h3", {}, t("label.properties")), el("div", {}, l.properties.map((p) => tag(p))), el("h3", {}, t("label.table")), el("code", {}, l.table)];
}

/** Add a node's neighbours to the drawing. */
async function expand(id, quiet = false) {
  const cut = id.indexOf("|"), c = ctx;
  try {
    const { graph: g } = await api.neighbours(c.role, c.state.at, c.state.known, id.slice(0, cut), id.slice(cut + 1));
    if (!c.current()) return;
    extra.vertices.push(...g.vertices);
    extra.edges.push(...g.edges);
    const seen = new Set(), once = (k) => !seen.has(k) && seen.add(k);
    const base = current.g.graph;
    for (const v of base.vertices) seen.add(idOf(v.label, v.key));
    extra.vertices = extra.vertices.filter((v) => once(idOf(v.label, v.key)));
    paint(false);
    if (!quiet) { graph.select(id); c.set({ node: id }); }
  } catch (e) { if (!quiet) parts.side.prepend(fail(e)); else throw e; }
}
