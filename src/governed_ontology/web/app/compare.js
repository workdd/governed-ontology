// Compare roles: one query, run side by side under different roles and times, with what each run can see drawn alike.
import { STATIC, api } from "./api.js";
import { COLORS, OTHER, S, el, fail, full, icon, loading, muted, rowsTable, tag } from "./dom.js";
import { page } from "./screens.js";
import { t } from "./strings.js";

let main, scenarios = null, shown = -1, turn = 0;
const edited = new Map();

export const compare = {
  timeline: false,
  mount(root) { main = root; shown = -1; main.replaceChildren(el("div", { class: "page" }, loading())); },
  async show(c) {
    try { scenarios ||= (await api.scenarios()).scenarios; } catch (e) { main.replaceChildren(el("div", { class: "page" }, fail(e))); return; }
    if (!c.current()) return;
    if (!scenarios.length) { main.replaceChildren(page("compare", {}, muted(t("compare.none")))); return; }
    const i = c.state.s >= 0 && c.state.s < scenarios.length ? c.state.s : 0, sc = scenarios[i];
    if (i === shown) return;
    shown = i;
    const text = el("textarea", { id: "sc-query", readonly: STATIC, spellcheck: "false", "aria-label": t("compare.edit") });
    text.value = edited.get(i)?.text ?? sc.cypher;
    const columns = el("input", { size: 28, readonly: STATIC, value: edited.get(i)?.columns ?? sc.columns.join(", ") });
    const out = el("div", { class: "runs", id: "runs" }, loading()), key = el("div", { class: "legend" });
    const run = async () => {
      const mine = ++turn;  // a slower earlier answer must not overwrite this one
      out.classList.add("busy");
      if (!STATIC) edited.set(i, { text: text.value, columns: columns.value });
      try {
        const r = await api.compare(i, { cypher: text.value, columns: columns.value, runs: sc.runs, labels: sc.labels || [] });
        if (mine !== turn) return;
        const all = union(r.runs);
        out.replaceChildren(...r.runs.map((x) => column(x, all)));
        key.replaceChildren(...(all.labels.length ? [...Object.entries(all.color).map(([g, col]) => el("span", {}, swatch(col), g)), el("span", {}, swatch(OTHER), t("compare.visible")),
          el("span", {}, el("i", { class: "sw hole" }), t("compare.hidden")), el("span", {}, icon("lock"), t("compare.locked"))] : []));
      } catch (e) { if (mine === turn) out.replaceChildren(fail(e)); } finally { if (mine === turn) out.classList.remove("busy"); }
    };
    main.replaceChildren(page("compare", {}, el("div", { class: "tabs", role: "group", "aria-label": t("compare.pick") }, scenarios.map((x, j) => el("button", { class: j === i ? "on" : null, "aria-pressed": String(j === i), onclick: () => c.set({ s: j }) }, x.title))),
      el("p", {}, sc.description), out, key, el("details", {}, el("summary", {}, t("compare.edit")), text, el("div", { class: "row" },
        c.session.language === "sql" ? "" : el("label", { class: "muted" }, t("compare.columns"), " ", columns), STATIC ? "" : el("button", { class: "primary", onclick: run }, t("compare.run"))))));
    await run();
  },
};

const swatch = (color) => el("i", { class: "sw", style: { background: color } });

// every vertex and edge any run saw, so each column can show what it lacks
function union(runs) {
  const labels = runs.find((r) => r.graph)?.graph.labels || [], keys = Object.fromEntries(labels.map((l) => [l, new Map()])), edges = new Map(), groups = new Set();
  for (const r of runs) {
    for (const v of r.graph?.vertices || []) {
      if (!keys[v.label].has(v.key)) keys[v.label].set(v.key, v.text);
      if (v.group !== null && v.group !== undefined) groups.add(String(v.group));
    }
    for (const e of r.graph?.edges || []) edges.set(JSON.stringify([e.label, e.from, e.to]), e);
  }
  const n = (k) => { const m = /-?\d+(\.\d+)?/.exec(k); return m ? parseFloat(m[0]) : NaN; };
  for (const l of labels) keys[l] = new Map([...keys[l]].sort((a, b) => n(a[0]) - n(b[0]) || a[0].localeCompare(b[0])));
  return { labels, keys, edges, color: Object.fromEntries([...groups].sort().map((g, i) => [g, COLORS[i] || OTHER])) };
}

function column(r, all) {
  const denied = /permission denied for (?:table|relation) "?([\w]+)"?/.exec(r.error || "");
  const cut = r.graph?.truncated?.length ? t("compare.sample", { labels: r.graph.truncated.join(", ") }) : "";
  return el("section", { class: "run" }, el("h2", {}, r.label), el("div", { class: "tags" }, tag(r.role ? t("compare.role", { role: r.role }) : t("compare.login"), "info"),
    tag(r.as_of ? t("compare.as_of", { at: r.as_of.slice(0, 10) }) : t("compare.as_of_now")), r.known_at ? tag(t("compare.known", { at: full(r.known_at) }), "warn") : ""),
  r.graph ? draw(r, all) : "", denied ? el("div", { class: "note" }, icon("lock"), " ", t("compare.denied", { label: denied[1] })) : r.error ? fail({ message: r.error })
    : muted(t("compare.returned", { n: r.rows.length }), r.truncated ? t("compare.cut") : "", cut),
  !r.error && r.rows.length ? el("details", { open: !r.graph }, el("summary", {}, t("compare.rows")), rowsTable(r.rows)) : "", el("details", {}, el("summary", {}, t("compare.settings")), el("pre", {}, r.settings.join("\n"))));
}

function draw(run, all) {
  const cw = 116, gap = 52, rh = 34, top = 34, nh = 26, pad = 8, rows = Math.max(1, ...all.labels.map((l) => all.keys[l].size));
  const W = pad * 2 + all.labels.length * cw + (all.labels.length - 1) * gap, H = top + rows * rh + 6, at = {};
  const svg = S("svg", { viewBox: `0 0 ${W} ${H}`, width: "100%", role: "img", "aria-label": run.label });
  const seen = new Map((run.graph.vertices || []).map((v) => [`${v.label}|${v.key}`, v])), denied = new Set(run.graph.denied.map((d) => d.label)), sampled = new Set(run.graph.truncated);
  const mine = new Set(run.graph.edges.map((x) => JSON.stringify([x.label, x.from, x.to])));
  all.labels.forEach((l, i) => {
    const x = pad + i * (cw + gap);
    svg.append(S("text", { x: x + cw / 2, y: 18, "text-anchor": "middle", class: denied.has(l) ? "col no" : "col" }, `${denied.has(l) ? "🔒 " : ""}${l}`));
    [...all.keys[l].keys()].forEach((k, j) => { at[`${l}|${k}`] = [x, top + j * rh]; });
  });
  for (const [id, e] of all.edges) {
    const a = at[e.from.join("|")], b = at[e.to.join("|")];
    if (!a || !b) continue;
    const right = b[0] > a[0];
    svg.append(S("line", { x1: a[0] + (right ? cw : 0), y1: a[1] + nh / 2, x2: b[0] + (right ? 0 : cw), y2: b[1] + nh / 2, class: mine.has(id) ? "link on" : "link" }, S("title", {}, e.label)));
  }
  for (const l of all.labels) for (const [k, text] of all.keys[l]) {
    const [x, y] = at[`${l}|${k}`], v = seen.get(`${l}|${k}`), part = !v && sampled.has(l), fill = v ? (v.group != null ? all.color[String(v.group)] : OTHER) : "#fff";
    const name = v ? v.text + (v.group != null ? ` (${v.group})` : "") : text;
    svg.append(S("g", { class: v ? "box" : part ? "box part" : "box gone" }, S("rect", { x, y, width: cw, height: nh, rx: 6, class: "body" }), S("rect", { x: x + 6, y: y + 8, width: 10, height: 10, rx: 3, fill, stroke: v ? fill : "#b9c1bd" }),
      S("text", { x: x + 22, y: y + 17 }, name.length > 15 ? `${name.slice(0, 14)}…` : name), S("title", {}, v ? `${name}\n${JSON.stringify(v.properties)}` : t(part ? "compare.in_sample" : "compare.unseen"))));
  }
  return svg;
}
