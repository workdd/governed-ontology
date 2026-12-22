// Access as a picture: roles on the left, labels on the right, a line for each membership and each grant.
// The lines come from the applied version and the memberships; the rows and the check of a line are asked as the role.
import { STATIC, api } from "./api.js";
import { COLORS, OTHER, el, fail, full, icon, muted, shapeIcon, tag } from "./dom.js";
import { t } from "./strings.js";

const ROW = 54, ROLE_W = 128, LABEL_W = 150, GAP = 84, ACROSS = 290;
const FONT = "-apple-system, Segoe UI, Roboto, Helvetica Neue, Arial, sans-serif";

/** Control points that let a line leave and arrive level, so that the rule beside its end can be read. */
function bend(e) {
  const a = e.source().position(), b = e.target().position(), dx = b.x - a.x, dy = b.y - a.y, len = Math.hypot(dx, dy) || 1;
  return [{ x: dx * 0.32, y: 0 }, { x: dx * 0.56, y: dy }].map((p) => ({ w: (p.x * dx + p.y * dy) / (len * len), d: (-p.x * dy + p.y * dx) / len }));
}

const STYLE = [
  { selector: "node", style: {
    shape: "round-rectangle", width: "data(w)", height: 40, label: "data(text)", "font-family": FONT, "font-size": 12, "font-weight": 600, color: "#24292b", "text-valign": "center",
    "text-wrap": "wrap", "text-max-width": "data(room)", "background-color": "#fff", "border-width": 1.5, "border-color": "#7d8683" } },
  { selector: "node.label", style: { "border-width": 3, "border-color": "data(color)" } },
  { selector: "node.locked", style: { "background-color": "#eef1ef", color: "#6d7472", "border-width": 1.5, "border-style": "dashed", "border-color": "#a3aca8" } },
  { selector: "node.focus", style: { "background-color": "#1f6f78", "border-color": "#1f6f78", color: "#fff" } },
  { selector: "edge", style: {
    width: 1.6, "line-color": "#7d8683", "target-arrow-color": "#7d8683", "target-arrow-shape": "triangle", "arrow-scale": 0.8, "curve-style": "unbundled-bezier", "edge-distances": "node-position",
    "control-point-weights": (e) => bend(e).map((p) => p.w), "control-point-distances": (e) => bend(e).map((p) => p.d), "source-endpoint": "90deg", "target-endpoint": "270deg", "font-family": FONT, "font-size": 11, color: "#24292b",
    "text-background-color": "#fff", "text-background-opacity": 0.94, "text-background-padding": 3, "target-text-offset": "data(offset)" } },
  { selector: "edge.member", style: { "line-color": "#a3aca8", "target-arrow-color": "#a3aca8", width: 1.4, "target-arrow-shape": "vee" } },
  { selector: "edge.rule", style: { "line-style": "dashed", "line-dash-pattern": [6, 4] } },
  { selector: "edge.path", style: { width: 2.6, "line-color": "#1f6f78", "target-arrow-color": "#1f6f78", "z-index": 5 } },
  { selector: "edge.said", style: { "target-label": "data(text)" } },
  { selector: "edge.stray", style: { width: 2.6, "line-color": "#b42318", "target-arrow-color": "#b42318" } },
  { selector: "edge.hot", style: { "underlay-color": "#1f6f78", "underlay-opacity": 0.14, "underlay-padding": 5 } },
  { selector: "edge.picked", style: { "underlay-color": "#1f6f78", "underlay-opacity": 0.24, "underlay-padding": 7, width: 3.4 } },
  { selector: "edge.ok", style: { "line-color": "#2f7d4f", "target-arrow-color": "#2f7d4f" } },
  { selector: "edge.leak", style: { "line-color": "#b42318", "target-arrow-color": "#b42318" } },
  { selector: "edge.over", style: { "line-color": "#c98a00", "target-arrow-color": "#c98a00" } },
  { selector: ".dim", style: { opacity: 0.22 } },
];

const mine = { links: false, focus: null, picked: null, asker: null };  // what the reader chose; kept while the timeline moves
let cy = null;

const count = (n) => n.toLocaleString("en-US");

/** The rule of a label as a short text, with the values that let this role in. */
function ruleText(rule, role) {
  if (!rule) return "";
  if (!rule.column) return t("access.rule_parent", { edge: rule.from_edge });
  const values = role?.values[role.at];
  const own = !role || !rule.role ? t("access.rule_any", { column: rule.column })
    : values?.length ? t("access.rule", { column: rule.column, values: values.slice(0, 3).map((v) => v || '""').join(", ") + (values.length > 3 ? "…" : "") }) : t("access.rule_none", { column: rule.column });
  const open = rule.if_missing === "readers" && !rule.from_edge ? ` ${t("access.rule_or_none")}` : "";
  return rule.from_edge ? t("access.rule_from", { edge: rule.from_edge, rule: own }) : own + open;
}

/** The picture for this view: {box, draw}; draw runs once the box is on the page. */
export function accessGraph(c, o, a) {
  const names = new Set(a.roles.map((r) => r.role)), roleOf = new Map(a.roles.map((r) => [r.role, r]));
  if (mine.asker !== c.role) { mine.focus = null; mine.picked = null; mine.asker = c.role; }
  if (!names.has(mine.focus)) mine.focus = null;
  const vertexLabels = a.labels.filter((l) => l.kind === "vertex").map((l) => l.label);
  const canvas = el("div", { class: "map", id: "access-map", role: "img", "aria-label": t("access.graph_label", { role: c.who }) }), panel = el("aside", { class: "beside", id: "access-side", "aria-live": "polite" });
  const legend = el("div", { class: "legend" }), modes = el("div", { class: "seg", role: "group", "aria-label": t("access.show") });
  const box = el("section", { class: "picture" }, el("div", { class: "row" }, modes, legend), el("div", { class: "split" }, canvas, panel));
  const ordered = [...a.labels].sort((x, y) => (x.kind === "edge") - (y.kind === "edge"));  // the links below the nodes
  const seen = new Map(o.labels.map((l) => [l.label, l.visible]));

  const focus = () => mine.focus || (names.has(a.role) ? a.role : null);
  const counted = () => focus() !== null && focus() === c.who;  // the overview holds the counts of the role in View as
  function reach(role) {  // the role itself and every role it is in
    const out = new Set(role ? [role] : []);
    for (const r of out) for (const p of roleOf.get(r)?.in || []) out.add(p);
    return out;
  }
  const grantsOf = (role) => { const all = reach(role); return a.grants.filter((g) => all.has(g.role)); };
  // rows a role gets from the database although no reader list leads there: a grant made by hand
  const strays = () => (a.spec_known && counted() ? a.labels.filter((l) => seen.get(l.label) > 0 && !grantsOf(focus()).some((g) => g.label === l.label)).map((l) => ({ role: focus(), label: l.label, stray: true })) : []);
  const locked = (label) => focus() !== null && ((counted() && seen.get(label) === null) || !(grantsOf(focus()).some((g) => g.label === label) || strays().some((g) => g.label === label)));
  const same = (g, h) => g && h && g.role === h.role && g.label === h.label;
  const said = (label, role) => ruleText(a.labels.find((l) => l.label === label).rule, role ? { ...roleOf.get(role), at: label } : null);

  function elements() {
    const labels = ordered.filter((l) => mine.links || l.kind === "vertex"), out = [], y = new Map();
    labels.forEach((l, i) => y.set(l.label, i * ROW));
    const depth = new Map(), far = (r) => { if (!depth.has(r)) { depth.set(r, 0); depth.set(r, Math.max(-1, ...roleOf.get(r).in.map(far)) + 1); } return depth.get(r); };
    a.roles.forEach((r) => far(r.role));
    const middle = (labels.length - 1) * ROW / 2, place = new Map(), columns = [];
    for (const r of a.roles) (columns[depth.get(r.role)] ||= []).push(r);
    columns.forEach((column, d) => {
      const pull = (r) => {  // near what it leads to, so that lines cross less
        const ys = d ? r.in.map((p) => place.get(p)) : a.grants.filter((g) => g.role === r.role && y.has(g.label)).map((g) => y.get(g.label));
        return ys.length ? ys.reduce((s, v) => s + v, 0) / ys.length : middle;
      };
      const step = Math.max(ROW, Math.min(ROW * 1.7, ((labels.length - 1) * ROW) / Math.max(1, column.length)));
      column.map((r) => [pull(r), r]).sort((p, q) => p[0] - q[0]).forEach(([, r], i) => place.set(r.role, middle + (i - (column.length - 1) / 2) * step));
      for (const r of column) {
        out.push({ group: "nodes", classes: "role", data: { id: `role:${r.role}`, role: r.role, text: r.role, w: ROLE_W, room: ROLE_W - 10 }, position: { x: -d * (ROLE_W + GAP), y: place.get(r.role) } });
      }
    });
    for (const l of labels) {
      const i = vertexLabels.indexOf(l.label);
      out.push({ group: "nodes", classes: "label", data: { id: `label:${l.label}`, label: l.label, text: l.label, color: COLORS[i] || OTHER, w: LABEL_W, room: LABEL_W - 12 }, position: { x: ACROSS + (ROLE_W + LABEL_W) / 2, y: y.get(l.label) } });
    }
    for (const r of a.roles) for (const p of r.in) out.push({ group: "edges", classes: "member", data: { id: `in:${r.role}|${p}`, source: `role:${r.role}`, target: `role:${p}`, from: r.role, to: p, offset: 0 } });
    for (const g of [...a.grants, ...strays()]) {
      if (!y.has(g.label)) continue;
      const rule = a.labels.find((l) => l.label === g.label).rule;
      out.push({ group: "edges", classes: `grant${rule ? " rule" : ""}${g.stray ? " stray" : ""}`, data: { id: `may:${g.role}|${g.label}`, source: `role:${g.role}`, target: `label:${g.label}`, grant: g, offset: 84 } });
    }
    return out;
  }

  /** Highlight the paths of the role in focus, lock what it has no grant for, and write the rules on its lines. */
  function dress() {
    const role = focus(), on = reach(role);
    cy.batch(() => {
      cy.elements().removeClass("dim focus path said locked");
      cy.nodes(".role").forEach((n) => { const r = n.data("role"); if (r === role) n.addClass("focus"); else if (role && !on.has(r)) n.addClass("dim"); });
      cy.nodes(".label").forEach((n) => {
        const label = n.data("label"), no = locked(label), rows = seen.get(label);
        n.toggleClass("locked", no);
        n.data("text", no ? `🔒 ${label}` : counted() && rows !== null && rows !== undefined ? `${label}\n${count(rows)}` : label);
      });
      cy.edges(".member").forEach((e) => { if (role) e.addClass(on.has(e.data("from")) ? "path" : "dim"); });
      cy.edges(".grant").forEach((e) => {
        const g = e.data("grant"), lit = on.has(g.role) && !locked(g.label);
        if (role) e.addClass(lit ? "path" : "dim");
        const text = said(g.label, role && lit ? role : null);
        e.data({ text, offset: 18 + 3.1 * text.length });  // its end stays clear of the label
        if (e.data("text") && (!role || lit)) e.addClass("said");
      });
      cy.edges().removeClass("picked ok leak over");
      if (mine.picked) cy.getElementById(`may:${mine.picked.role}|${mine.picked.label}`).addClass("picked").removeClass("dim");
    });
    beside();
    keys(role);
  }

  function keys(role) {
    const line = (cls) => el("i", { class: `ln ${cls}` });
    modes.replaceChildren(...[false, true].map((links) => el("button", { class: mine.links === links ? "on" : null, "aria-pressed": String(mine.links === links), "data-links": String(links),
      onclick: () => { mine.links = links; build(); } }, t(links ? "access.links" : "access.nodes"))));
    legend.replaceChildren(el("span", {}, line("member"), t("access.key_member")), el("span", {}, line("all"), t("access.key_all")), el("span", {}, line("rule"), t("access.key_rule")),
      strays().length ? el("span", {}, line("stray"), t("access.key_stray")) : "", role ? el("span", {}, icon("lock"), t("access.key_lock", { role })) : "");
  }

  // ------------------------------------------------------------ the panel
  const past = () => (c.state.at ? muted(t("access.past")) : "");
  const shape = (label, on = true) => (vertexLabels.includes(label) ? shapeIcon(vertexLabels.indexOf(label), on) : "");
  function beside() {
    if (mine.picked && !same(mine.picked, [...a.grants, ...strays()].find((g) => same(g, mine.picked)))) mine.picked = null;  // no such grant at this instant
    if (mine.picked) { grantCard(mine.picked); return; }
    const role = focus(), notes = [a.spec_known ? "" : muted(t("access.own")), a.left_out ? muted(t("access.more", { n: a.left_out })) : ""];
    if (!role) { panel.replaceChildren(el("h2", {}, t("access.all_title")), el("p", {}, t("access.all_help", { login: c.session.login })), ...notes); return; }
    const r = roleOf.get(role), all = [...grantsOf(role), ...strays()].filter((g) => !locked(g.label)), may = ordered.filter((l) => all.some((g) => g.label === l.label)), not = ordered.filter((l) => !may.includes(l));
    const line = (l) => el("button", { class: "line grant", "data-label": l.label, onclick: () => pick(all.find((g) => g.label === l.label)) },
      el("span", {}, shape(l.label), l.label, l.rule ? el("span", { class: "muted small" }, ` ${said(l.label, role)}`) : ""), el("b", {}, counted() ? count(seen.get(l.label) ?? 0) : ""));
    panel.replaceChildren(mine.focus ? closer(() => { mine.focus = null; dress(); }) : "", el("h2", {}, t(c.state.at ? "access.title_at" : "access.title_now", { role, at: full(c.state.at) })),
      muted(r.in.length ? t("access.in", { roles: r.in.join(", ") }) : t("access.in_none")), past(),
      mine.focus && r.can_view_as && role !== c.role ? el("button", { onclick: () => c.go({ role: role === (c.session.start_as || "") ? null : role, known: null, node: null }) }, t("access.open", { role })) : "",
      r.unknown_then ? el("p", {}, t("access.unknown_then", { role })) : may.length ? el("div", {}, may.map(line)) : el("p", {}, t("access.nothing", { role })),
      not.length && !r.unknown_then ? el("div", {}, not.map((l) => el("div", { class: "line off" }, el("span", {}, shape(l.label, false), l.label), el("span", { class: "muted" }, icon("lock"), t("access.no_grant"))))) : "", ...notes);
  }
  const closer = (act) => el("button", { class: "close", "aria-label": t("access.close"), title: t("access.close"), onclick: act }, icon("close"));

  /** One grant: the rows the role gets through it, and whether these are the rows the rules give it. */
  function grantCard(g) {
    const l = a.labels.find((x) => x.label === g.label), lit = focus() && reach(focus()).has(g.role), who = lit ? focus() : g.role;
    const rows = el("div", { class: "big", id: "grant-rows" }, "…"), check = el("div", { id: "grant-check", role: "status" }, el("span", { class: "muted loading" }, t("access.checking"))), rule = l.rule;
    panel.replaceChildren(closer(() => { mine.picked = null; dress(); }), el("h2", {}, shape(g.label), `${g.role} → ${g.label}`),
      el("p", {}, g.stray ? t("access.stray", { role: g.role, label: g.label }) : `${t("access.grant", { role: g.role, label: g.label })}. ${who !== g.role ? t("access.through", { who, role: g.role }) : ""}`),
      el("div", { class: "why" }, !rule ? t("access.rule_help_all") : [rule.from_edge ? `${t("access.rule_help_from", { edge: rule.from_edge })} ` : "", rule.role ? t("access.rule_help", { template: rule.role, column: rule.column }) : "", el("div", {}, el("b", {}, said(g.label, who))),
        t(rule.if_missing === "readers" ? "access.missing_readers" : "access.missing_deny", { what: rule.from_edge ? t("access.missing_parent", { edge: rule.from_edge }) : t("access.missing_value", { column: rule.column }) })]),
      past(), el("h3", {}, t("access.visible", { role: who })), rows, el("h3", {}, t("access.check")), check);
    const still = () => c.current() && same(mine.picked, g) && panel.contains(check);
    if (!roleOf.get(who).can_view_as) {
      rows.replaceChildren("–");
      check.replaceChildren(muted(t(STATIC ? "access.unseen_copy" : "access.unseen", { role: who })));
      return;
    }
    if (who === c.who) rows.replaceChildren(count(seen.get(g.label) ?? 0));
    api.matrix([who], c.state.at, true, c.role).then((m) => {
      if (!still()) return;
      const cell = m.rows.find((r) => r.role === who)?.cells[g.label];
      rows.replaceChildren(typeof cell === "number" ? count(cell) : cell === null ? t("access.no_grant") : "–");
      const probes = m.audit?.[who] || {}, [found, kind] = verdict(l.kind === "edge" ? probes.any_edge : probes[`label:${g.label}`], g, m.unchecked?.[who]?.[l.kind === "edge" ? "any_edge" : `label:${g.label}`]);
      check.replaceChildren(found, l.kind === "edge" && kind ? muted(t("access.links_together")) : "", m.audit_error ? muted(m.audit_error) : "");
      if (kind) cy.getElementById(`may:${g.role}|${g.label}`).addClass(kind);
    }).catch((e) => { if (still()) { check.replaceChildren(fail(e)); if (rows.textContent === "…") rows.replaceChildren("–"); } });
  }

  function pick(g) { mine.picked = g; dress(); }
  function build() {
    cy.elements().remove();
    cy.add(elements());
    const rows = Math.max(a.labels.filter((l) => mine.links || l.kind === "vertex").length, a.roles.length / 2);
    canvas.style.setProperty("min-height", `${Math.min(860, Math.max(300, rows * ROW + 50))}px`);
    cy.resize();
    fit();
    dress();
  }
  const fit = () => { cy.fit(undefined, 14); if (cy.zoom() > 1.15) { cy.zoom(1.15); cy.center(); } };

  return { box, draw() {
    cy?.destroy();
    cy = window.cytoscape({ container: canvas, style: STYLE, minZoom: 0.2, maxZoom: 2, userZoomingEnabled: false, userPanningEnabled: false, boxSelectionEnabled: false, autoungrabify: true, autounselectify: true });
    window.accessMap = cy;  // for tests and the curious
    cy.on("tap", "edge.grant", (e) => pick(e.target.data("grant")));
    cy.on("tap", "node.role", (e) => {
      const role = e.target.data("role");
      mine.picked = null;
      if (roleOf.get(role).can_view_as && role !== c.who && c.session.roles.includes(role)) c.go({ role: role === (c.session.start_as || "") ? null : role, known: null });
      else { mine.focus = role === c.who ? null : role; dress(); }
    });
    cy.on("tap", (e) => { if (e.target === cy && (mine.picked || mine.focus)) { mine.picked = null; mine.focus = null; dress(); } });
    cy.on("mouseover", "edge.grant, node.role", (e) => { canvas.classList.add("hand"); if (e.target.isEdge()) e.target.addClass("hot"); });
    cy.on("mouseout", "edge.grant, node.role", (e) => { canvas.classList.remove("hand"); e.target.removeClass("hot"); });
    build();
    const mineCy = cy;
    new ResizeObserver(() => { if (cy === mineCy && canvas.isConnected) { cy.resize(); fit(); } }).observe(canvas);
  } };
}

/** What the check of a role's label says, as [a tag with an icon, the class of its line]. */
function verdict(found, g, unsure = 0) {
  const say = (kind, ic, text) => el("span", { class: `tag big-tag ${kind}` }, icon(ic), " ", text), n = /\d+/.exec(found || "")?.[0];
  if (found === "ok" && unsure) return [say("warn", "warn", t("access.unsure", { n: unsure })), null];
  if (found === "ok") return [say("ok", "check", t("access.matches")), "ok"];
  if (found?.startsWith("leak")) return [say("bad", "close", t("access.leaks", { n })), "leak"];
  if (found?.startsWith("over")) return [say("warn", "warn", t("access.misses", { n })), "over"];
  if (found === "denied") return [say("off", "lock", t("access.refused")), null];
  return [tag(t(g.stray ? "access.unchecked_open" : "access.unchecked")), null];
}
