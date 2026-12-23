// The screens beside Explore: Changes, Access, Versions, Loads and Query.
import { STATIC, api, staticInfo } from "./api.js";
import { accessGraph } from "./access.js";
import { KINDS, SIGN, chips } from "./diff.js";
import { S, day, el, fail, full, icon, loading, muted, note, num, row, rowsTable, show, table, tag } from "./dom.js";
import { loadChanges, release } from "./loads.js";
import { t } from "./strings.js";

let main;
export const page = (area, values, ...kids) => el("div", { class: "page" }, el("h1", {}, t(`${area}.title`)), el("p", { class: "lead" }, t(`${area}.lead`, values)), ...kids);
const mount = (root) => { main = root; main.replaceChildren(el("div", { class: "page" }, loading())); };

/** A screen whose content is one async function of the context: an element, or {page, draw} when something is drawn once it is on the page. */
const screen = (timeline, draw) => ({
  timeline, mount,
  async show(c) {
    try {
      const content = await draw(c);
      if (!c.current()) return;
      main.replaceChildren(content.page || content);
      await content.draw?.();
    } catch (e) { if (c.current()) main.replaceChildren(el("div", { class: "page" }, fail(e), el("button", { onclick: () => c.set({}) }, t("app.retry")))); }
  },
});

// ----------------------------------------------------------------- changes
const only = { change: null, label: null };

export const changes = screen(true, async (c) => {
  const { state, stops, role } = c, out = el("div", { id: "changes" }), lead = { role: c.who };
  if (stops.length < 2) return page("changes", lead, muted(t(stops.length || !c.session.has_past ? "changes.need_two" : "time.none")));
  const last = stops[stops.length - 1].at, at = state.at || last;
  if (!state.from) {  // start from the load before
    const i = Math.max(1, stops.findIndex((s) => s.at === at));
    c.set({ from: stops[i - 1].at, at: stops[i].at === last ? null : stops[i].at, known: null });
    return page("changes", lead, loading());
  }
  const [a, b] = [state.from, at].sort((x, y) => Date.parse(x) - Date.parse(y));
  const [d, h] = await Promise.all([a === b ? null : api.changes(role, a, b), api.history(role)]);
  const draw = () => out.replaceChildren(...(d ? list(c, d, draw) : [muted(t("changes.none"))]));
  draw();
  const times = h.loads.map((l) => l.as_of);
  return page("changes", lead, note(t("changes.pick")), el("h2", {}, t("changes.from_to", { from: full(a), to: full(b) })), out,
    el("h2", {}, t("changes.rows")), el("div", { class: "charts" }, Object.entries(h.series).filter(([, s]) => s.some((v) => v !== null)).map(([n, s]) => spark(n, s, times))));
});

function list(c, d, draw) {
  const end = (e) => `${e[0]} ${e[1]}`;
  const chip = (what, value, ...text) => el("button", { class: "chip", "aria-pressed": String(only[what] === value),
    onclick: () => { only[what] = only[what] === value ? null : value; draw(); } }, ...text);
  const totals = Object.fromEntries(KINDS.map((k) => [k, Object.values(d.labels).reduce((s, l) => s + l[k], 0)]));
  const rows = d.changes.filter((x) => (!only.change || x.change === only.change) && (!only.label || x.label === only.label));
  return [...(d.warnings || []).map((w) => el("div", { class: "err" }, w)),
    d.changes.length ? el("div", { class: "chips" }, chips(totals, only.change, (k) => { only.change = k; draw(); }), el("span", { class: "gap" }),
      Object.entries(d.labels).map(([l, n]) => chip("label", l, `${l} `, el("span", { class: "muted" }, n.added + n.removed + n.changed))), el("span", { class: "gap" }), el("button", { id: "on-graph", onclick: () => c.go({ view: "explore", node: null, mode: null }) }, t("changes.on_graph"))) : muted(t("changes.none")),
    d.not_compared.length ? muted(t("changes.not_compared", { labels: d.not_compared.join(", ") })) : "",
    rows.length ? table([t("changes.change"), t("changes.label"), t("changes.key"), t("changes.what")], rows.map((x) => row(tag(`${SIGN[x.change]} ${t(`explore.${x.change}`)}`, "mod"), x.label,
      x.from ? "" : el("button", { class: "link", onclick: () => c.go({ view: "explore", node: `${x.label}|${x.key}` }) }, x.key),
      el("div", {}, x.text ? el("b", {}, `${x.text} `) : null, x.from ? `${end(x.from)} → ${end(x.to)} ` : null,
        x.was_to !== undefined ? el("span", { class: "muted" }, `(${t("changes.was", { from: end(x.was_from), to: end(x.was_to) })}) `) : null,
        x.fields ? Object.entries(x.fields).map(([k, [p, q]]) => el("div", {}, `${k}: `, el("s", {}, show(p)), " → ", el("b", {}, show(q))))
          : el("span", { class: "muted" }, Object.entries(x.properties).map(([k, v]) => `${k}: ${show(v)}`).join(", ")))))) : "",
    d.truncated ? muted(t("changes.more")) : ""];
}

function spark(name, points, times) {
  const w = 300, h = 84, pad = 20, vals = points.map((v) => v ?? 0), max = Math.max(1, ...vals) * 1.15, n = points.length;
  const x = (i) => pad + (n === 1 ? (w - 2 * pad) / 2 : (i * (w - 2 * pad)) / (n - 1)), y = (v) => h - pad - (v / max) * (h - 2 * pad);
  const say = (i) => `${day(times[i], times)}: ${points[i] === null ? t("changes.no_access") : points[i].toLocaleString("en-US")}`;
  const value = el("b", {}, say(n - 1));
  const svg = S("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", role: "img", "aria-label": `${name}. ${times.map((_, i) => say(i)).join(", ")}`, onmouseleave: () => { value.textContent = say(n - 1); } },
    S("line", { x1: pad, x2: w - pad, y1: h - pad, y2: h - pad, class: "axis" }), S("polyline", { points: vals.map((v, i) => `${x(i)},${y(v)}`).join(" "), class: "spark" }),
    vals.map((v, i) => S("g", { onmouseenter: () => { value.textContent = say(i); } }, S("rect", { x: x(i) - (w - 2 * pad) / n / 2, y: 0, width: (w - 2 * pad) / n, height: h, class: "hit" }),
      S("circle", { cx: x(i), cy: y(v), r: i === n - 1 ? 4 : 2.5, class: points[i] === null ? "sparkdot off" : "sparkdot" }))));
  return el("div", { class: "card" }, el("div", { class: "line plain" }, el("span", {}, name), value), svg);
}

// ------------------------------------------------------------------ access
let asked = [];
export const access = screen(true, async (c) => {
  const box = el("div", {}), input = el("input", { id: "mroles", size: 34, placeholder: t("access.roles_hint"), value: asked.join(", "), readonly: STATIC });
  const wanted = () => input.value.split(/[\s,]+/).filter(Boolean);
  const [o, a] = await Promise.all([c.overview(), api.access(c.role, c.state.at)]);
  if (!c.current()) return null;  // accessGraph keeps what was picked for the role shown now
  const picture = accessGraph(c, o, a);
  const load = async (audit) => {
    if (audit) box.replaceChildren(el("div", { class: "muted loading" }, t("access.running")));
    try {
      const m = await api.matrix(asked.length ? asked : c.session.roles.length <= 12 ? c.session.roles : [], c.state.at, audit, c.role);
      if (c.current()) box.replaceChildren(matrix(c, m));
    } catch (e) { if (c.current()) box.replaceChildren(fail(e)); }
  };
  await load(false);
  const whole = page("access", {}, picture.box, el("h2", {}, t("access.counts")), el("div", { class: "row" }, STATIC ? "" : el("label", { class: "muted" }, t("access.roles"), " ", input),
    STATIC ? "" : el("button", { onclick: () => { asked = wanted(); load(false); } }, t("access.reload")),
    el("button", { id: "audit", onclick: () => load(true) }, t("access.audit"))), box,
  el("div", { class: "legend" }, el("span", {}, tag("12", "info"), t("access.key_count")), el("span", {}, icon("lock"), t("access.no_grant"))),
  el("h2", {}, t("access.rules")), table([t("access.label"), t("access.kind"), t("access.table"), t("access.readers"), t("access.rows")], o.labels.map((l) =>
    row(el("b", {}, l.label), l.kind === "edge" ? `${l.from} → ${l.to}` : t("label.vertex"), el("code", {}, l.table), el("div", {}, l.readers.map((r) => tag(r))),
      !l.row_rule ? el("span", { class: "muted" }, t("access.every")) : l.row_rule.from_edge ? t("label.rows_edge", { edge: l.row_rule.from_edge }) : `${l.row_rule.column} → ${l.row_rule.role}`))));
  return { page: whole, draw: picture.draw };
});

function matrix(c, m) {
  const head = [t("access.role"), ...m.labels.map((l) => ({ t: l, num: true }))];
  if (m.audit) head.splice(1, 0, t("access.audit_head"));
  const rows = m.rows.map((r) => {
    const mine = c.session.roles.includes(r.role) && r.can_view_as;
    const name = mine ? el("button", { class: "link", title: t("access.open", { role: r.role }), onclick: () => c.go({ view: "explore", role: r.role, node: null }) }, r.role) : r.role;
    const cells = r.can_view_as ? m.labels.map((l) => num(r.cells[l] === null ? el("span", { class: "muted", title: t("access.no_grant") }, icon("lock")) : tag(r.cells[l].toLocaleString("en-US"), r.cells[l] ? "info" : "off")))
      : [el("td", { colspan: m.labels.length, class: "muted" }, t("access.no_switch"))];
    const tr = el("tr", { class: r.role === c.role ? "on" : null }, el("td", {}, name), cells);
    if (m.audit) {
      const a = Object.entries(m.audit[r.role] || {}), bad = a.filter(([, v]) => v.startsWith("leak")), over = a.filter(([, v]) => v.startsWith("over")), unsure = Math.max(0, ...Object.values(m.unchecked?.[r.role] || {}));
      tr.firstChild.after(el("td", {}, bad.length ? bad.map(([k, v]) => tag(`${k}: ${v}, ${t("access.leak")}`, "bad")) : over.length ? over.map(([k, v]) => tag(`${k}: ${v}, ${t("access.over")}`, "warn")) : tag(t("access.ok"), "ok"), unsure ? muted(t("access.unsure", { n: unsure })) : ""));
    }
    return tr;
  });
  return el("div", {}, table(head, rows, "matrix"), m.audit_error ? el("div", { class: "err" }, m.audit_error) : "", el("div", { class: "muted matrix-at" }, t("access.at", { at: m.as_of === "now" ? t("app.now") : full(m.as_of) })));
}

// ---------------------------------------------------------------- versions
export const versions = screen(false, async (c) => {
  const vs = (await api.versions()).versions, kind = { certified: "ok", review: "warn", superseded: "off", rejected: "bad" };
  if (!vs.length) return page("versions", {}, muted(t("versions.empty")));
  const pick = (id, i) => { const s = el("select", { id }, vs.map((v) => el("option", { value: v.version }, `v${v.version}`))); s.value = vs[Math.max(0, i)].version; return s; };
  const from = pick("dfrom", vs.length - 2), to = pick("dto", vs.length - 1), out = el("div", { id: "diffs" });
  const compare = async () => {
    try {
      const d = (await api.diff(from.value, to.value)).changes;
      out.replaceChildren(d.length ? table([t("versions.change"), t("versions.label"), t("versions.detail"), t("versions.flags")], d.map((x) => row(x.kind, x.label, el("pre", {}, x.detail),
        el("div", {}, x.widens_access ? tag(t("versions.widens"), "bad") : "", x.inferred ? tag(t("versions.inferred"), "info") : "")))) : muted(t("versions.none")));
    } catch (e) { out.replaceChildren(fail(e)); }
  };
  await compare();
  return page("versions", {}, STATIC ? "" : note(t("app.as_login", { login: c.session.login })), table([t("versions.version"), t("versions.status"), t("versions.proposed"), t("versions.approvers"), t("versions.certified"), t("versions.applied")],
    vs.map((v) => row(el("b", {}, `v${v.version}`), el("div", {}, tag(v.status, kind[v.status]), v.version === c.session.applied_version ? tag(t("versions.current"), "info") : ""), v.proposed_by ?? "", (v.approvers || []).join(", "), full(v.certified_at), full(v.applied_at)))),
  el("div", { class: "row" }, el("label", { class: "muted" }, t("versions.from"), " ", from), el("label", { class: "muted" }, t("versions.to"), " ", to), el("button", { onclick: compare }, t("versions.show"))), out);
});

// ------------------------------------------------------------------- loads
const RUN = { succeeded: "ok", failed: "bad", interrupted: "bad", running: "info" }, DATA = { fresh: "ok", stale: "bad", unknown: "off" };
let opened = null;
function took(s) {
  if (s === null || s === undefined) return "–";
  if (s < 60) return `${s < 1 ? s.toFixed(2) : s < 10 ? s.toFixed(1) : Math.round(s)} s`;
  const m = Math.floor(Math.round(s) / 60);
  return m < 60 ? `${m} min ${Math.round(s) % 60} s` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

export const loads = screen(false, async (c) => {
  const [{ graphs }, info] = await Promise.all([api.loads(c.role), staticInfo()]);
  const as = STATIC ? "" : note(t("app.as_login", { login: c.session.login }));
  const made_up = info.sample_loads ? el("div", { class: "why", id: "sample-loads" }, tag(t("app.sample"), "warn"), " ", t("loads.sample")) : "";
  const picture = await loadChanges(c, graphs.find((x) => x.graph === c.session.graph), !!info.sample_loads, (run) => {
    const there = () => document.getElementById(`failure-${run.id}`);
    if (opened && opened !== c.session.graph) { opened = c.session.graph; c.set({}); }
    const wait = (n) => { const tr = there(); if (tr) { tr.scrollIntoView({ block: "center" }); tr.focus(); } else if (n) setTimeout(() => wait(n - 1), 100); };
    wait(50);
  });
  if (!graphs.length) return { page: page("loads", {}, picture.box, el("h2", {}, t("loads.runs")), as, muted(t("loads.none")), muted(t("loads.none_help"))), draw: picture.draw };
  const g = graphs.find((x) => x.graph === opened) || graphs.find((x) => x.graph === c.session.graph) || graphs[0];
  const list = table([t("loads.graph"), t("loads.data"), t("loads.success"), t("loads.schedule"), t("loads.next"), t("loads.last"), t("loads.max_age")], graphs.map((x) => {
    const last = x.last_run, tr = row(el("button", { class: "link", onclick: () => { opened = x.graph; c.set({}); } }, x.graph), el("div", {}, tag(x.state, DATA[x.state]), x.missed ? tag(t("loads.missed"), "bad") : null),
      el("div", {}, x.last_success ? [full(x.last_success), muted(t("loads.ago", { age: x.age }))] : t("loads.none_seen")),
      el("div", {}, x.schedule ? [el("code", {}, x.schedule), muted(x.time_zone)] : muted(t("loads.not_recorded"))),
      el("div", {}, x.next_run && (!STATIC || info.sample_loads) ? full(x.next_run) : "–", x.missed ? muted(t("loads.none_since", { at: full(x.missed) })) : null, x.note ? muted(x.note) : null),
      el("div", {}, last ? [tag(last.status, RUN[last.status]), muted(last.seconds === null ? t("loads.since", { at: full(last.started_at) }) : took(last.seconds))] : "–"),
      x.max_age || el("span", { class: "muted" }, t("loads.not_set")));
    if (x === g) tr.className = "on";
    return tr;
  }));
  const n = (k) => ({ t: t(`loads.${k}`), num: true });
  const whole = page("loads", {}, picture.box, el("h2", {}, t("loads.runs")), as, made_up, list,
    el("p", { class: "muted small" }, t("loads.zone", { zone: `UTC${g.now.slice(-6)}` })), el("h2", {}, t("loads.took_title", { graph: g.graph })), durations(g.runs),
    el("h2", {}, t("loads.failures")), g.failures.length ? table([t("loads.started"), t("loads.result"), t("loads.by"), t("loads.error")], g.failures.map((x) => {
      const tr = row(full(x.started_at), tag(x.status, "bad"), x.trigger, x.error);
      if (g.graph === c.session.graph) { tr.id = `failure-${x.id}`; tr.tabIndex = -1; }
      return tr;
    })) : muted(t("loads.no_failures")),
    el("h2", {}, t("loads.latest")), g.runs.length ? table([t("loads.started"), t("loads.finished"), n("took"), t("loads.result"), t("loads.by"), t("loads.version"), n("read"), n("created"), n("closed")], g.runs.map((x) =>
      row(full(x.started_at), full(x.finished_at), num(took(x.seconds)), tag(x.status, RUN[x.status]), `${x.trigger}, ${x.run_by}`, x.ontology_version ? `v${x.ontology_version}` : "",
        ...[x.rows_read, x.versions_created, x.versions_closed].map((v) => num(v?.toLocaleString("en-US")))))) : muted(t("loads.before")));
  return { page: whole, draw: picture.draw };
});

loads.leave = release;  // the graphs of the page that is left

// one column per run, oldest first; its height is how long the run took
function durations(runs) {
  const list = runs.filter((r) => r.seconds !== null).reverse();
  if (!list.length) return muted(t("loads.no_finished"));
  const w = 900, h = 170, left = 64, right = 8, top = 18, base = h - 22, max = Math.max(...list.map((r) => r.seconds), 0.1);
  const slot = (w - left - right) / Math.max(list.length, 12), bar = Math.min(24, slot - 2), y = (s) => base - (s / max) * (base - top);
  const say = el("div", { class: "muted say" }), latest = list[list.length - 1];
  const tell = (r) => { say.textContent = t("loads.run", { at: full(r.started_at), status: r.status, took: took(r.seconds), trigger: r.trigger }) + (r.error ? `. ${r.error}` : ""); };
  const svg = S("svg", { viewBox: `0 0 ${w} ${h}`, width: "100%", role: "img", "aria-label": t("loads.chart"), onmouseleave: () => tell(latest) },
    [0, max / 2, max].map((s) => [S("line", { x1: left, x2: w - right, y1: y(s), y2: y(s), class: "grid" }), S("text", { x: left - 8, y: y(s) + 4, "text-anchor": "end", class: "date" }, s ? took(s) : "0")]),
    list.map((r, i) => {
      const bad = r.status !== "succeeded", x = left + i * slot + (slot - bar) / 2, p = Math.min(y(r.seconds), base - 2), k = Math.min(4, base - p, bar / 2);  // rounded at the data end only
      return S("g", { tabindex: 0, class: "bar", onmouseenter: () => tell(r), onfocus: () => tell(r) }, S("rect", { class: "hit", x: left + i * slot, y: 0, width: slot, height: base }),
        S("path", { class: bad ? "badbar" : "goodbar", d: `M${x} ${base}V${p + k}Q${x} ${p} ${x + k} ${p}H${x + bar - k}Q${x + bar} ${p} ${x + bar} ${p + k}V${base}Z` }),
        bad ? S("text", { x: x + bar / 2, y: p - 5, "text-anchor": "middle", class: "badtext" }, "✕") : null);
    }), S("text", { x: left, y: h - 5, class: "date" }, full(list[0].started_at)),
    list.length > 6 ? S("text", { x: left + list.length * slot, y: h - 5, "text-anchor": "end", class: "date" }, full(latest.started_at)) : null);
  tell(latest);
  return el("div", { class: "card" }, svg, say, el("div", { class: "legend" }, el("span", {}, el("i", { class: "sw good" }), t("loads.good")), el("span", {}, el("i", { class: "sw bad" }), `✕ ${t("loads.bad")}`)));
}

// ------------------------------------------------------------------- query
const typed = { text: null, columns: "label, n" };
export const query = {
  timeline: true, mount,
  async show(c) {
    const lead = t(c.session.language === "sql" ? "query.lead_sql" : "query.lead_cypher", { role: c.who });
    const head = [el("h1", {}, t("query.title")), el("p", { class: "lead" }, lead)];
    if (STATIC) {
      main.replaceChildren(el("div", { class: "page" }, head, el("div", { class: "why" }, t("query.copy"), el("pre", {}, "pip install governed-ontology\ngoverned-ontology dashboard --graph YOUR_GRAPH")),
        el("textarea", { readonly: true, "aria-label": t("query.text") }, c.session.count_query)));
      return;
    }
    const out = el("div", { id: "result" }), say = el("span", { class: "muted", id: "said", role: "status" });
    const text = el("textarea", { id: "cypher", "aria-label": t("query.text"), spellcheck: "false", oninput: (e) => { typed.text = e.target.value; } });
    text.value = typed.text ?? c.session.count_query;
    const columns = el("input", { id: "columns", size: 28, value: typed.columns, oninput: (e) => { typed.columns = e.target.value; } });
    const run = async () => {
      say.textContent = t("app.loading");
      try {
        const r = await api.query({ cypher: text.value, columns: columns.value, role: c.role || null, as_of: c.state.at, known_at: c.state.known });
        out.replaceChildren(r.rows.length ? rowsTable(r.rows) : muted(t("query.none")));
        say.textContent = t("query.done", { n: r.rows.length, cut: r.truncated ? t("query.cut") : "", at: r.as_of ? full(r.as_of) : t("app.now") });
      } catch (e) { out.replaceChildren(fail(e)); say.textContent = ""; }
    };
    text.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); run(); } });
    main.replaceChildren(el("div", { class: "page" }, head, text, el("div", { class: "row" }, c.session.language === "sql" ? "" : el("label", { class: "muted" }, t("query.columns"), " ", columns),
      el("button", { class: "primary", id: "run-query", onclick: run }, t("query.run")), say), out));
    if (typed.ran) run();  // the role or the instant changed: ask again
    typed.ran = true;
  },
};
