// What each load changed, per label, as the picked role sees it; and one load drawn on the graph.
// The counts come from what the role reads before and after a load, never from the load's own record.
import { api } from "./api.js";
import { KINDS, SIGN, brisk, chips, fieldsOf, mark, saying } from "./diff.js";
import { S, day, el, fail, full, icon, loading, muted, num, row, shapeIcon, show, table, tag } from "./dom.js";
import { Graph, idOf, moment, overlay, roomOf } from "./graph.js";
import { layout } from "./layout.js";
import { t } from "./strings.js";

const STACK = ["changed", "added", "removed"];  // from the baseline up: changes are few, and on one line they compare across the loads
const asked = new Map();  // by role: counting takes a while, and a click on a load shows the page again. The timeline is kept as long
let stage = null, legendOf = null, back = null;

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
  stage ||= el("div", { class: "stage" });  // moves from page to page with the canvas in it: Cytoscape stops painting for good once its canvas leaves its parent
  legendOf = el("div", { class: "legend" });
  const title = first ? t("loads.drawn_first", { at: full(picked.as_of) }) : t("loads.drawn", { at: full(picked.as_of), before: full(picked.before) });
  let aim = loads.indexOf(picked);  // two quick clicks are two steps, also before the first is drawn
  const move = (by) => { const l = loads[aim + by]; if (l) { aim += by; toLoad(c, loads, l, by < 0 ? "prev" : "next"); } };
  const switches = modes(), step = (name, by) => el("button", { "data-step": name, onclick: () => move(by), disabled: !loads[aim + by], title: t(`loads.step_${name}`), "aria-label": t(`loads.step_${name}`) }, icon(name));
  const zoom = (name, ic, act) => el("button", { onclick: act, title: t(`explore.${name}`), "aria-label": t(`explore.${name}`) }, icon(ic));
  const box = el("section", { class: "picture" }, head, rows.length ? el("div", { class: "card" }, bars(c, loads, rows, kinds, picked, failuresOf(runs, loads), sample, toFailure)) : muted(t("loads.changes_nothing", { role: who })),
    no.length ? el("p", { class: "muted", id: "locked-labels" }, icon("lock"), " ", t("loads.locked", { role: who, labels: no.join(", ") })) : "",
    el("div", { class: "row" }, el("div", { class: "seg", id: "load-steps" }, step("prev", -1), step("next", 1)), el("h2", { id: "drawn-title", "aria-live": "polite" }, title), switches, el("span", { class: "grow" }),
      el("div", { class: "seg" }, zoom("zoom_in", "plus", () => view?.main.zoom(1.3)), zoom("zoom_out", "minus", () => view?.main.zoom(1 / 1.3)), el("button", { onclick: () => view?.main.frame(view.graphs.flatMap((g) => g.around())) }, t("explore.fit_changes")), el("button", { onclick: () => view?.main.fit() }, t("explore.fit")))),
    el("div", { class: `split${mode === "side" ? " side" : ""}` }, stage, panel), legendOf, notes.length ? el("p", { class: "muted" }, notes.join(" ")) : "", asTable(loads, rows));
  return { box, draw: () => { restore(box); return drawLoad(c, picked, loads, kinds, panel, switches); } };
}

/** Show another load. The page is built anew for it, so keep in mind what had the focus and where the drawing was. */
function toLoad(c, loads, l, step) {
  back = { step, load: l.as_of, top: document.getElementById("load-steps").getBoundingClientRect().top };
  c.go({ at: l === loads[loads.length - 1] ? null : l.as_of, node: null });
}

function restore(box) {
  if (!back) return;
  const { step, load, top } = back, steps = box.querySelector("#load-steps");
  back = null;
  const to = step ? steps.querySelector(`[data-step=${step}]:enabled`) || steps.querySelector(":enabled") : box.querySelector(`[data-load="${load}"]`);
  to?.focus({ preventScroll: true });
  if (!step) return;  // and the button stays under the pointer, whether the page scrolls or, on a phone, the window
  const off = () => steps.getBoundingClientRect().top - top;
  box.closest("#main").scrollTop += off();
  window.scrollBy(0, off());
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
  const left = 132, right = 8, top = 24, rh = 32, room = 24, w = 960, base = top + rows.length * rh, h = base + 22;
  const columns = [];
  loads.forEach((l, i) => { columns.push(...failures.filter((f) => f.before === i), { load: l }); });
  columns.push(...failures.filter((f) => f.before === loads.length));
  const slot = (w - left - right) / Math.max(columns.length, 8), bar = Math.min(22, slot * 0.36), times = loads.map((l) => l.as_of);
  const whole = loads.filter((l) => l.before !== null), most = Math.max(1, ...(whole.length ? whole : loads).flatMap((l) => rows.map((r) => sum(l.labels[r.label]))));
  const told = (l) => {
    const what = rows.filter((r) => sum(l.labels[r.label])).map((r) => `${r.label}: ${say(l.labels[r.label])}`), not = l.not_compared.length ? `${t("loads.not_compared_help", { role: c.who, labels: l.not_compared.join(", ") })}.` : "";
    const about = unsure([l]).filter(Boolean).join(" ");
    return `${t("loads.column", { at: full(l.as_of), what: what.length ? `${what.join("; ")}.` : `${t("loads.column_none", { role: c.who })}.` })} ${not} ${about}`.trim();
  };
  const line = el("div", { class: "muted say" }), tell = (text) => { line.textContent = text; }, rest = () => tell(told(picked));
  const act = (f) => ({ onclick: f, onkeydown: (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); f(); } } });
  const every = Math.ceil(54 / slot);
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
        ...act(() => toLoad(c, loads, l)) },
      S("rect", { x: x + 1, y: 4, width: slot - 2, height: h - 5, rx: 4, class: "band" }),
      rows.map((r, j) => {
        const y0 = top + (j + 1) * rh, v = l.labels[r.label], total = sum(v), g = S("g", { "data-label": r.label });
        if (l.not_compared.includes(r.label)) return S("text", { x: mid, y: y0 - 7, "text-anchor": "middle", class: "date" }, "n/a", S("title", {}, t("loads.not_compared")));
        if (!total) return null;
        const cut = total > most, unit = room / (cut ? total : most);
        let y = y0;
        for (const k of STACK) {
          if (!v[k]) continue;
          const tall = Math.max(1, v[k] * unit);
          g.append(S("rect", { x: mid - bar / 2, y: y - tall, width: bar, height: tall, rx: 1.5, class: k }));
          y -= tall + 1;
        }
        if (v.changed) g.append(S("text", { x: mid + bar / 2 + 3, y: y0 - 2, class: "count changed" }, `${SIGN.changed}${brisk(v.changed)}`));  // the number beside the bar, so that the bar need not be longer than it is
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
const MODES = ["diff", "side"], albums = new Map();  // by role: every load, and the one place each node has in all of them
let mode = "diff";

/** The graph after each load and what the load changed, with the places. Only what the role reads at these instants takes part. */
function album(role, loads) {
  if (!albums.has(role)) { const p = collect(role, loads); albums.set(role, p); p.catch(() => albums.delete(role)); }
  return albums.get(role);
}

async function collect(role, loads) {
  const graphs = new Map(), changes = new Map(), failed = new Map(), todo = [];  // failed: by question, so that one load too slow to read does not take the others with it
  for (const at of new Set(loads.flatMap((l) => [l.before, l.as_of]).filter(Boolean))) todo.push([at, async () => graphs.set(at, (await api.graph(role, at)).graph)]);
  for (const l of loads) if (l.before !== null) todo.push([`to ${l.as_of}`, async () => changes.set(l.as_of, await api.changes(role, l.before, l.as_of))]);
  await Promise.all([1, 2, 3, 4].map(async () => { while (todo.length) { const [at, ask] = todo.shift(); try { await ask(); } catch (e) { failed.set(at, e); } } }));
  const ids = [], links = [], crowds = [];
  const broken = (l) => failed.get(l.as_of) || failed.get(l.before) || failed.get(`to ${l.as_of}`);
  if (loads.every(broken)) throw [...failed.values()][0];  // and ask again next time
  for (const l of loads) {
    const g = graphs.get(l.as_of);
    if (broken(l)) continue;
    if (l.before === null) changes.set(l.as_of, { truncated: false, not_compared: [], labels: l.labels, changes: g.vertices.map((v) => ({ ...v, kind: "vertex", change: "added" })) });  // nothing was there before
    const all = overlay(g, changes.get(l.as_of));
    for (const { vertices, edges } of [all, graphs.get(l.before) || { vertices: [], edges: [] }]) {
      ids.push(...vertices.map((v) => idOf(v.label, v.key)));
      links.push(...edges.map((e) => [idOf(...e.from), idOf(...e.to)]));
    }
    crowds.push(roomOf(all.vertices, all.marks));
  }
  return { graphs, changes, broken, places: layout(ids, links, crowds) };
}

/** Diff or Side by side: buttons that draw the same load another way. */
function modes() {
  return el("div", { class: "seg", id: "load-modes", role: "group", "aria-label": t("loads.show") }, MODES.map((m) =>
    el("button", { "data-show": m, onclick: () => { mode = m; on.turn?.(); } }, t(`loads.mode_${m}`))));
}

let view = null, on = {};  // the graphs on the page, {key, graphs, main, heads, places}; and what the load that is drawn does when one of them is used
const kept = new Map();  // by way of drawing: the part of the picture the reader chose to look at

/** Let go of the graphs: when the page is left, or drawn another way. */
export function release() {
  if (!view) return;
  if (view.main.moved || view.main.framed) kept.set(view.key, { moved: view.main.moved, framed: view.main.framed, zoom: view.main.cy.zoom(), pan: { ...view.main.cy.pan() } });
  for (const g of view.graphs) g.destroy();
  view = null;
  window.loadMap = window.loadMapBefore = undefined;
  stage.replaceChildren();
}

/** The canvases for a way of drawing, each time new: one, or two that show the same part; the older one only where there is an older load. */
function build(side, first, places, kinds) {
  const key = side ? "side" : "diff", alone = side && first;
  if (view && view.places !== places) { release(); kept.clear(); }  // another role
  if (view?.key === key && view.alone === alone) return;
  release();
  const canvas = (id) => el("div", { class: "map tall", id, role: "img" }), right = canvas("load-map"), left = side && !first ? canvas("load-map-before") : null, heads = side ? [el("h3", {}), el("h3", {})] : [];
  stage.classList.toggle("side", side);
  stage.replaceChildren(...(side ? [el("div", { class: "pane", id: "pane-before" }, heads[0], left || el("p", { class: "muted", id: "no-before" })), el("div", { class: "pane", id: "pane-after" }, heads[1], right)] : [right]));
  const make = (root, other) => new Graph(root, { inPage: true, onPick: (x) => on.card?.(x.id), onOpen() {}, onClear: () => on.card?.(null),
    onPoint: (id) => { on.row?.(id); other()?.point(id); }, onRoom: (n) => on.room?.(root.id, n), onView: () => { if (other()) other().follow(view.graphs.find((g) => g !== other())); } });
  view = { key, alone, places, heads, graphs: [] };
  if (left) view.graphs.push(make(left, () => view?.graphs[1]));
  view.graphs.push(make(right, () => (left ? view?.graphs[0] : null)));
  view.main = view.graphs[view.graphs.length - 1];
  for (const g of view.graphs) { g.kinds = kinds; g.keep(places); }
  view.fresh = true;
  [window.loadMap, window.loadMapBefore] = [view.main, left ? view.graphs[0] : undefined];  // for tests and the curious
}

/** The part of the picture that was last looked at this way. */
function look() {
  const was = kept.get(view.key), { main } = view;
  if (!was) return;
  if (!was.moved) main.frame(was.framed);
  else { main.moved = true; main.cy.viewport({ zoom: was.zoom, pan: was.pan }); }
}

async function drawLoad(c, load, loads, kinds, panel, switches) {
  on = {};
  if (!albums.has(c.role)) panel.replaceChildren(loading());
  let all;
  try { all = await album(c.role, loads); } catch (e) { if (c.current()) panel.replaceChildren(fail(e)); return; }
  if (!c.current()) return;
  const broken = all.broken(load);
  stage.classList.toggle("busy", !!broken);  // what it still shows is another load
  if (broken) { for (const b of switches.children) b.disabled = true; panel.replaceChildren(fail(broken), el("button", { onclick: () => { albums.delete(c.role); c.set({}); } }, t("app.retry"))); return; }
  const first = load.before === null, d = all.changes.get(load.as_of), base = all.graphs.get(load.as_of), old = all.graphs.get(load.before) || { vertices: [], edges: [], truncated: [] };
  const crowded = el("span", { hidden: true }, t("explore.crowded"));
  const left = new Map();  // by canvas: how many changes have no name there
  on.room = (id, n) => { left.set(id, n); crowded.hidden = ![...left.values()].some(Boolean); };
  const both = overlay(base, d), byName = (vs) => new Map(vs.map((v) => [idOf(v.label, v.key), v]));
  if (first) for (const e of both.edges) both.marks.set(linkOf(e), { change: "added", says: "" });
  const nodes = byName(both.vertices), idFor = (x) => (x.kind === "vertex" ? idOf(x.label, x.key) : linkOf(x)), byId = new Map(d.changes.map((x) => [idFor(x), x]));
  const end = (e) => nodes.get(idOf(...e))?.text || e.join(" ");
  let open = [null], only = null;
  on.turn = () => {
    const side = mode === "side";
    for (const b of switches.children) { b.classList.toggle("on", b.dataset.show === mode); b.setAttribute("aria-pressed", String(b.dataset.show === mode)); }
    stage.parentNode.classList.toggle("side", side);
    left.clear();
    build(side, first, all.places, kinds);
    const pictures = side ? [...(first ? [] : [moment(old, d, false)]), moment(base, d, true)] : [both], dates = first || !side ? [load.as_of] : [load.before, load.as_of];
    view.graphs.forEach((g, i) => {
      g.cy.resize();  // the canvas may have another place on the page
      g.draw(pictures[i].vertices, pictures[i].edges, pictures[i].marks);
      if (only) g.isolate(only);
      g.root.setAttribute("aria-label", t(side ? "loads.drawn_label_at" : first ? "loads.drawn_label_first" : "loads.drawn_label", { role: c.who, at: full(dates[i]), before: full(load.before) }) + g.spoken());
    });
    if (view.fresh) look();
    view.fresh = false;
    if (side) {
      view.heads[0].textContent = first ? t("loads.no_before") : t("loads.head_before", { at: full(load.before) });
      view.heads[1].textContent = t("loads.head_after", { at: full(load.as_of) });
      if (first) stage.querySelector("#no-before").textContent = t("loads.no_before_help", { at: full(load.as_of) });
    }
    legendOf.replaceChildren(el("span", {}, el("i", { class: `ring ${side ? "thin" : "mod"}` }), t(side ? "loads.key_side" : "loads.key_diff")), side || first ? "" : el("span", {}, el("i", { class: "ring quiet" }), t("loads.quiet")),
      base.truncated.length ? el("span", {}, t("loads.cut", { labels: base.truncated.join(", ") })) : "", crowded);
    on.card(...open);
  };
  on.card = (id, picked) => {  // links between the same two nodes are one line: a row of the list means its own change, the line all of them
    if (!nodes.has(id) && !byId.has(id)) id = null;
    open = [id, picked];
    for (const g of view.graphs) g.select(id);
    panel.replaceChildren(...(!id ? listed() : nodes.has(id) ? card(c, nodes.get(id), byId.get(id), kinds, load) : linkCard(picked ? [picked] : d.changes.filter((x) => idFor(x) === id), end)));
  };
  on.row = (id) => {  // the pointer is on a node: show its row
    for (const b of panel.querySelectorAll("[data-node]")) {
      const hit = b.dataset.node === id;
      b.classList.toggle("on", hit);
      if (hit) panel.scrollTop += Math.min(0, b.offsetTop - panel.scrollTop) + Math.max(0, b.offsetTop + b.offsetHeight - panel.scrollTop - panel.clientHeight);
    }
  };
  let pressed = null;
  const point = (id) => { for (const g of view?.graphs || []) g.point(id); };
  const listed = () => {
    const total = Object.fromEntries(KINDS.map((k) => [k, Object.values(d.labels).reduce((s, l) => s + l[k], 0)]));
    if (!sum(total)) return [el("p", {}, `${t("changes.none")}.`)];
    const line = (x) => {
      const id = idFor(x), what = saying(fieldsOf(x, end));
      return el("button", { class: "line change", "data-node": id, onclick: () => on.card(id, x), onmouseenter: () => point(id), onmouseleave: () => point(null), onfocus: () => point(id), onblur: () => point(null) },
        el("span", {}, mark(x.change), x.kind === "vertex" ? [shapeIcon(kinds.indexOf(x.label)), nodes.get(id).text] : `${end(x.from)} → ${end(x.to)}`, what ? el("span", { class: "what" }, what) : ""), el("span", { class: "muted" }, x.label));
    };
    const rows = first ? [] : d.changes.filter((x) => !only || x.change === only).sort((a, b) => STACK.indexOf(a.change) - STACK.indexOf(b.change));
    return [el("div", { class: "chips" }, chips(total, only, (k) => { only = k; for (const g of view.graphs) g.isolate(k); on.card(null); panel.querySelector(`[data-kind=${k || pressed}]`)?.focus(); pressed = k; })), muted(t("loads.drawn_help")), ...rows.map(line),
      d.truncated ? muted(t("loads.more")) : "", d.not_compared.length ? muted(t("loads.not_compared_help", { role: c.who, labels: d.not_compared.join(", ") })) : ""];
  };
  on.turn();
}

const linkOf = (e) => `${e.label}|${idOf(...e.from)}|${idOf(...e.to)}`;
const closer = () => el("button", { class: "close", "aria-label": t("loads.back"), title: t("loads.back"), onclick: () => on.card(null) }, icon("close"));
const kindTag = (x) => tag(`${SIGN[x.change]} ${t(`explore.${x.change}`)}`, "mod");
const oldNew = (fields) => el("table", { class: "oldnew" }, el("thead", {}, el("tr", {}, el("th", {}), el("th", { scope: "col" }, t("loads.old")), el("th", { scope: "col" }, t("loads.new")))),
  el("tbody", {}, Object.entries(fields).map(([k, [a, b]]) => el("tr", {}, el("th", { scope: "row" }, k), el("td", {}, el("s", {}, show(a))), el("td", {}, "→ ", el("b", {}, show(b)))))));

/** A link of the drawing that the load changed, with each of its changes. */
function linkCard(changes, end) {
  const [x] = changes;
  return [closer(), el("h2", {}, `${end(x.from)} → ${end(x.to)}`), muted(x.label), ...changes.flatMap((c) => {
    const fields = fieldsOf(c, end);
    return [kindTag(c), Object.keys(fields).length ? oldNew(fields) : ""];
  })];
}

/** A node of the drawing: its properties, old and new where the load changed them. */
function card(c, v, x, kinds, load) {
  const at = x?.change === "removed" ? load.before : load.as_of;
  const line = (k, value) => el("div", { class: "line" }, el("span", {}, k), el("b", {}, value)), fields = x?.fields || {};
  return [closer(), el("h2", {}, shapeIcon(kinds.indexOf(v.label)), v.text), muted(t("node.key", { label: v.label, key: v.key })),
    x ? kindTag(x) : muted(t("loads.quiet")), x?.change === "added" && load.before !== null ? muted(t("node.entered")) : "",
    Object.keys(fields).length ? oldNew(fields) : "",
    el("h3", {}, t("loads.properties_at", { at: full(at) })), ...Object.entries(v.properties || {}).map(([k, value]) => line(k, show(value))),
    el("button", { onclick: () => c.go({ view: "explore", at, from: null, node: idOf(v.label, v.key) }) }, t("loads.open"))];
}
