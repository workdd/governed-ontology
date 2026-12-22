// What each load changed, per label, as the picked role sees it; and one load drawn on the graph.
// The counts come from what the role reads before and after a load, never from the load's own record.
import { api } from "./api.js";
import { S, day, el, fail, full, icon, muted, num, row, shapeIcon, show, table, tag } from "./dom.js";
import { Graph, idOf, overlay } from "./graph.js";
import { t } from "./strings.js";

const KINDS = ["added", "changed", "removed"], SIGN = { added: "+", changed: "~", removed: "−" }, KIND = { added: "ok", removed: "bad", changed: "warn" };
const asked = new Map();  // by role: counting takes a while, and a click on a load shows the page again. The timeline is kept as long
let graph = null, canvas = null, legendOf = null;

const sum = (n) => (n ? n.added + n.changed + n.removed : 0);
const brief = (n) => KINDS.filter((k) => n[k]).map((k) => `${SIGN[k]}${n[k].toLocaleString("en-US")}`).join(" ");
const say = (n) => KINDS.filter((k) => n[k]).map((k) => `${n[k].toLocaleString("en-US")} ${t(`explore.${k}`)}`).join(", ");

function counts(role) {
  if (!asked.has(role)) { const p = api.loadChanges(role); asked.set(role, p); p.catch(() => asked.delete(role)); }
  return asked.get(role);
}

/** {box, draw}. runs: the report of this graph's load runs, if the reader may see it. toFailure: go to a failed run. */
export async function loadChanges(c, runs, sample, toFailure) {
  const who = c.who, head = [el("h2", {}, t("loads.changes")), muted(t("loads.changes_lead", { role: who }))], section = (...kids) => ({ box: el("section", { class: "picture" }, head, ...kids), draw() {} });
  if (!c.session.has_past) return section(muted(t("loads.changes_store")));
  let d;
  const o = await c.overview();
  try { d = await counts(c.role); } catch (e) { return section(fail(e)); }
  if (!c.current()) return section();  // the canvas belongs to what is shown now
  if (!d.loads.length) return section(muted(t(!d.partial ? "loads.changes_none" : ["age", "postgres"].includes(c.session.store) ? "loads.changes_slow" : "loads.changes_store", { role: who })));
  const loads = [...d.loads].reverse(), time = Date.parse(c.state.at || "") || Infinity;  // oldest first
  const picked = loads.filter((l) => Date.parse(l.as_of) <= time).pop() || loads[0];  // the instant of the other screens, or the latest load
  const no = o.labels.filter((l) => l.visible === null).map((l) => l.label), rows = d.labels.filter((l) => loads.some((x) => sum(x.labels[l.label]) || x.not_compared.includes(l.label)));
  const still = d.labels.filter((l) => !rows.includes(l)).map((l) => l.label);
  const kinds = o.labels.filter((l) => l.kind === "vertex").map((l) => l.label);
  const notes = [loads[0].before === null && loads.length > 1 ? t("loads.first") : "", still.length ? t("loads.still", { labels: still.join(", ") }) : "", d.partial ? t("loads.partial") : "", ...unsure(loads)].filter(Boolean);
  const panel = el("aside", { class: "beside", id: "load-side", "aria-live": "polite" }), first = picked.before === null;
  canvas ||= el("div", { class: "map tall", id: "load-map", role: "img" });
  legendOf = el("div", { class: "legend" });
  canvas.setAttribute("aria-label", t("loads.drawn_label", { role: who, at: full(picked.as_of) }));
  const zoom = (name, ic, act) => el("button", { onclick: act, title: t(`explore.${name}`), "aria-label": t(`explore.${name}`) }, icon(ic));
  const box = el("section", { class: "picture" }, head, rows.length ? el("div", { class: "card" }, bars(c, loads, rows, kinds, picked, failuresOf(runs, loads), sample, toFailure)) : muted(t("loads.changes_nothing", { role: who })),
    no.length ? el("p", { class: "muted", id: "locked-labels" }, icon("lock"), " ", t("loads.locked", { role: who, labels: no.join(", ") })) : "",
    el("div", { class: "row" }, el("h2", { id: "drawn-title" }, t(first ? "loads.drawn_first" : "loads.drawn", { at: full(picked.as_of) })), el("span", { class: "grow" }),
      el("div", { class: "seg" }, zoom("zoom_in", "plus", () => graph.zoom(1.3)), zoom("zoom_out", "minus", () => graph.zoom(1 / 1.3)), el("button", { onclick: () => graph.fit() }, t("explore.fit")))),
    el("div", { class: "split" }, canvas, panel), legendOf, notes.length ? el("p", { class: "muted" }, notes.join(" ")) : "", asTable(loads, rows));
  return { box, draw: () => drawLoad(c, picked, kinds, panel) };
}

/** What makes counts unsure: versions that prune deleted, or more of them than are read. */
function unsure(loads) {
  const pruned = loads.filter((l) => l.pruned).map((l) => full(l.as_of)), most = [...new Set(loads.flatMap((l) => l.incomplete))];
  return [pruned.length ? t("loads.pruned", { at: pruned.join(", ") }) : "", most.length ? t("loads.incomplete", { labels: most.join(", ") }) : ""];
}

/** Each failed run with the column it stands before: that of the next load that went through. */
function failuresOf(runs, loads) {
  const started = new Map((runs?.runs || []).filter((r) => r.as_of).map((r) => [Date.parse(r.as_of), Date.parse(r.started_at)]));
  return (runs?.failures || []).map((run) => {
    const at = Date.parse(run.started_at), i = loads.findIndex((l) => (started.get(Date.parse(l.as_of)) ?? Date.parse(l.loaded_at)) > at);
    return { run, before: i < 0 ? loads.length : i };
  }).filter((f) => f.before > 0).reverse();  // one before the oldest load shown has no place here
}

// a row per label, a column per load; one scale for all, from the loads after the first, which brings everything
function bars(c, loads, rows, kinds, picked, failures, sample, toFailure) {
  const left = 132, right = 8, top = 24, rh = 30, room = 22, w = 960, base = top + rows.length * rh, h = base + 22;
  const columns = [];
  loads.forEach((l, i) => { columns.push(...failures.filter((f) => f.before === i), { load: l }); });
  columns.push(...failures.filter((f) => f.before === loads.length));
  const slot = (w - left - right) / Math.max(columns.length, 8), bar = Math.min(22, slot * 0.6), times = loads.map((l) => l.as_of);
  const whole = loads.filter((l) => l.before !== null), most = Math.max(1, ...(whole.length ? whole : loads).flatMap((l) => rows.map((r) => sum(l.labels[r.label]))));
  const told = (l) => {
    const what = rows.filter((r) => sum(l.labels[r.label])).map((r) => `${r.label}: ${say(l.labels[r.label])}`), not = l.not_compared.length ? `${t("loads.not_compared_help", { role: c.who, labels: l.not_compared.join(", ") })}.` : "";
    const about = unsure([l]).filter(Boolean).join(" ");
    return `${t("loads.column", { at: full(l.as_of), what: what.length ? `${what.join("; ")}.` : `${t("loads.column_none", { role: c.who })}.` })} ${not} ${about}`.trim();
  };
  const line = el("div", { class: "muted say" }), tell = (text) => { line.textContent = text; }, rest = () => tell(told(picked));
  const act = (f) => ({ onclick: f, onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); f(); } } });
  const latest = loads[loads.length - 1], every = Math.ceil(54 / slot);
  const svg = S("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", role: "group", "aria-label": t("loads.changes"), id: "load-bars", onmouseleave: rest },
    rows.map((r, i) => {
      const y = top + (i + 1) * rh, k = kinds.indexOf(r.label), name = r.label.length > 17 ? `${r.label.slice(0, 16)}…` : r.label;
      return [S("line", { x1: left, x2: w - right, y1: y, y2: y, class: "grid" }), S("text", { x: left - 10, y: y - 6, "text-anchor": "end", class: k < 0 ? "rowname link-name" : "rowname" }, name, S("title", {}, r.label))];
    }),
    columns.map(({ load: l, run }, i) => {
      const x = left + i * slot, mid = x + slot / 2;
      if (run) {
        const text = t("loads.failed_at", { at: full(run.started_at), error: run.error || run.status });
        return S("g", { class: "failure", role: "link", tabindex: 0, "aria-label": text, "data-run": run.id, onmouseenter: () => tell(text), onfocus: () => tell(text), ...act(() => toFailure(run)) },
          S("rect", { x: x + 1, y: 4, width: slot - 2, height: base - 4, rx: 4, class: "failband" }), S("text", { x: mid, y: 19, "text-anchor": "middle", class: "badtext" }, "✕"));
      }
      const on = l === picked, n = loads.indexOf(l);
      return S("g", { class: `per${on ? " on" : ""}`, role: "button", tabindex: 0, "aria-pressed": String(on), "aria-label": told(l), "data-load": l.as_of, onmouseenter: () => tell(told(l)), onfocus: () => tell(told(l)),
        ...act(() => c.go({ at: l === latest ? null : l.as_of, node: null })) },
      S("rect", { x: x + 1, y: 4, width: slot - 2, height: h - 5, rx: 4, class: "band" }),
      rows.map((r, j) => {
        const y0 = top + (j + 1) * rh, v = l.labels[r.label], total = sum(v), g = S("g", { "data-label": r.label });
        if (l.not_compared.includes(r.label)) return S("text", { x: mid, y: y0 - 7, "text-anchor": "middle", class: "date" }, "n/a", S("title", {}, t("loads.not_compared")));
        if (!total) return null;
        const cut = total > most, unit = room / (cut ? total : most);
        let y = y0;
        for (const k of KINDS) {
          if (!v[k]) continue;
          const tall = Math.max(2, v[k] * unit);
          g.append(S("rect", { x: mid - bar / 2, y: y - tall, width: bar, height: tall, rx: 1.5, class: k }));
          y -= tall + 1;
        }
        if (cut) g.append(S("path", { d: `M${mid - bar / 2 - 3} ${y0 - 16}l${bar + 6} -5v4l${-bar - 6} 5z`, class: "break" }));
        return g;
      }),
      (loads.length - 1 - n) % every === 0 || on ? S("text", { x: mid, y: h - 7, "text-anchor": "middle", class: on ? "date strong" : "date" }, day(l.as_of, times)) : null);
    }));
  rest();
  return [el("div", { class: "wide" }, svg), line, el("div", { class: "legend" }, KINDS.map((k) => el("span", {}, el("i", { class: `sw ${k}` }), `${SIGN[k]} ${t(`explore.${k}`)}`)),
    failures.length ? el("span", {}, el("b", { class: "cross" }, "✕"), ` ${t(sample ? "loads.key_failed_sample" : "loads.key_failed")}`) : "")];
}

function asTable(loads, rows) {
  return rows.length ? el("details", { id: "load-table" }, el("summary", {}, t("loads.as_table")), table([t("loads.load"), ...rows.map((r) => ({ t: r.label, num: true }))], [...loads].reverse().map((l) =>
    row(full(l.as_of), ...rows.map((r) => num(l.not_compared.includes(r.label) ? t("loads.not_compared") : sum(l.labels[r.label]) ? brief(l.labels[r.label]) : "")))))) : "";
}

// ------------------------------------------------------------- one load on the graph
async function drawLoad(c, load, kinds, panel) {
  graph ||= new Graph(canvas, { inPage: true, onPick: (x) => graph.card?.(x.id), onOpen() {}, onClear: () => graph.card?.(null) });  // needs its place on the page
  window.loadMap = graph;  // for tests and the curious
  graph.card = null;
  let g, d;
  try {
    [g, d] = await Promise.all([api.graph(c.role, load.as_of), load.before === null ? null : api.changes(c.role, load.before, load.as_of)]);
  } catch (e) { if (c.current()) { canvas.classList.add("busy"); panel.replaceChildren(fail(e)); } return; }
  if (!c.current()) return;
  canvas.classList.remove("busy");
  const first = !d, base = g.graph;
  d ||= { truncated: false, not_compared: [], labels: load.labels, changes: base.vertices.map((v) => ({ ...v, kind: "vertex", change: "added" })) };  // nothing was there before
  const { vertices, edges, marks } = overlay(base, d);
  if (first) for (const e of edges) marks.set(`${e.label}|${idOf(...e.from)}|${idOf(...e.to)}`, "added");
  graph.kinds = kinds;
  graph.draw(vertices, edges, marks, !first);
  graph.fit();
  const byId = new Map(d.changes.filter((x) => x.kind === "vertex").map((x) => [idOf(x.label, x.key), x])), nodes = new Map(vertices.map((v) => [idOf(v.label, v.key), v]));
  const end = (e) => nodes.get(idOf(...e))?.text || e.join(" ");
  graph.card = (id) => {
    if (!nodes.has(id)) id = null;
    graph.select(id);
    panel.replaceChildren(...(id ? card(c, nodes.get(id), byId.get(id), kinds, load) : listed()));
  };
  const listed = () => {
    const total = Object.fromEntries(KINDS.map((k) => [k, Object.values(d.labels).reduce((s, l) => s + l[k], 0)]));
    if (!sum(total)) return [el("p", {}, `${t("changes.none")}.`)];
    return [el("div", { class: "chips" }, KINDS.filter((k) => total[k]).map((k) => tag(`${SIGN[k]} ${total[k].toLocaleString("en-US")} ${t(`explore.${k}`)}`, KIND[k]))), muted(t("loads.drawn_help")),
      ...(first ? [] : d.changes).map((x) => (x.kind === "vertex" ? el("button", { class: "line", "data-node": idOf(x.label, x.key), onclick: () => graph.card(idOf(x.label, x.key)) }, el("span", {}, mark(x.change), shapeIcon(kinds.indexOf(x.label)), nodes.get(idOf(x.label, x.key)).text), el("span", { class: "muted" }, x.label))
        : el("div", { class: "line" }, el("span", { class: "wrap" }, mark(x.change), `${end(x.from)} → ${end(x.to)}`), el("span", { class: "muted" }, x.label)))),
      d.truncated ? muted(t("loads.more")) : "", d.not_compared.length ? muted(t("loads.not_compared_help", { role: c.who, labels: d.not_compared.join(", ") })) : ""];
  };
  legendOf.replaceChildren(...KINDS.map((k) => el("span", {}, el("i", { class: `ring ${k}` }), t(`explore.${k}`))), first ? "" : el("span", {}, el("i", { class: "ring quiet" }), t("loads.quiet")),
    base.truncated.length ? el("span", {}, t("loads.cut", { labels: base.truncated.join(", ") })) : "");
  graph.card(null);
}

const mark = (change) => el("b", { class: `mark ${change}`, title: t(`explore.${change}`) }, SIGN[change]);

/** A node of the drawing: its properties, old and new where the load changed them. */
function card(c, v, x, kinds, load) {
  const line = (k, value) => el("div", { class: "line" }, el("span", {}, k), el("b", {}, value)), fields = x?.fields || {};
  return [el("button", { class: "close", "aria-label": t("loads.back"), title: t("loads.back"), onclick: () => graph.card(null) }, icon("close")), el("h2", {}, shapeIcon(kinds.indexOf(v.label)), v.text), muted(t("node.key", { label: v.label, key: v.key })),
    x ? tag(`${SIGN[x.change]} ${t(`explore.${x.change}`)}`, KIND[x.change]) : muted(t("loads.quiet")), x?.change === "added" && load.before !== null ? muted(t("node.entered")) : "",
    Object.keys(fields).length ? el("table", { class: "oldnew" }, el("thead", {}, el("tr", {}, el("th", {}), el("th", { scope: "col" }, t("loads.old")), el("th", { scope: "col" }, t("loads.new")))),
      el("tbody", {}, Object.entries(fields).map(([k, [a, b]]) => el("tr", {}, el("th", { scope: "row" }, k), el("td", {}, el("s", {}, show(a))), el("td", {}, "→ ", el("b", {}, show(b))))))) : "",
    el("h3", {}, t("node.properties")), ...Object.entries(v.properties || {}).map(([k, value]) => line(k, show(value))),
    x?.change === "removed" ? "" : el("button", { onclick: () => c.go({ view: "explore", at: load.as_of, from: null, node: idOf(v.label, v.key) }) }, t("loads.open"))];
}
