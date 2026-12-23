// The shell: who looks, at which instant, on which screen. All of it is in the address, so a link shows the same view.
import { START, STATIC, TEAM, api, starting, staticInfo } from "./api.js";
import { compare } from "./compare.js";
import { $, el, fail, icon, muted, shapeIcon } from "./dom.js";
import { explore } from "./explore.js";
import { access, changes, loads, query, versions } from "./screens.js";
import { HOME, home } from "./start.js";
import { t } from "./strings.js";
import { signIn, signOut } from "./team.js";
import { Timeline, stopsOf } from "./timeline.js";
import { tour } from "./tour.js";

const SCREENS = { explore, compare, changes, access, versions, loads, query };
const OLD = { overview: "explore", scenarios: "compare", time: "changes" };  // links to the page before 0.19
const EMPTY = { view: "explore", role: null, at: null, from: null, known: null, node: null, mode: null, s: 0 };

let session, info = {}, state = { ...EMPTY }, mounted = null, turn = 0;
let line = { role: undefined, stops: [], more: false, activity: null };
const overviews = new Map();
const timeline = new Timeline($("time"), (patch) => set(patch));

function parse() {
  const [name, rest = ""] = location.hash.slice(1).split("?"), p = new URLSearchParams(rest), view = OLD[name] || name;
  const out = { ...EMPTY, view: SCREENS[view] ? view : "explore" };
  for (const k of ["role", "at", "from", "known", "node", "mode"]) if (p.has(k)) out[k] = p.get(k);
  if (p.has("s")) out.s = parseInt(p.get("s"), 10) || 0;
  const old = new URLSearchParams(location.search).get("scenario");  // ?scenario=N opened the Nth scenario
  if (old !== null && (!name || name === "scenarios")) { out.view = "compare"; out.s = p.has("s") ? out.s : parseInt(old, 10) || 0; }
  if (out.role && !session.roles.includes(out.role)) out.role = null;
  return out;
}
function address(s) {
  const p = new URLSearchParams();
  for (const k of ["role", "at", "from", "known", "node", "mode"]) if (s[k] !== null && s[k] !== undefined) p.set(k, s[k]);
  if (s.s) p.set("s", s.s);
  return `#${s.view}${[...p].length ? `?${p}` : ""}`;
}
/** Change the view and note it in the address; go() adds a step to the browser's history. */
function set(patch, push = false) {
  state = { ...state, ...patch };
  if (patch.view === "explore" && patch.node === undefined) state.node = null;
  history[push ? "pushState" : "replaceState"](null, "", address(state));
  render();
}
const go = (patch) => set(patch, true);

const roleNow = () => (state.role === null ? session.start_as || "" : state.role);

async function render() {
  const mine = ++turn, current = () => mine === turn, role = roleNow(), screen = SCREENS[state.view];
  document.body.dataset.asked = String(mine);
  for (const a of $("nav").querySelectorAll("a")) a.toggleAttribute("aria-current", a.dataset.view === state.view);
  $("role").value = role;
  document.title = `${t(`nav.${state.view}`)} · ${session.graph}`;
  document.body.dataset.view = state.view;
  if (mounted !== screen) { mounted?.leave?.(); mounted = screen; screen.mount($("main")); }
  $("time").hidden = !screen.timeline;
  if (!screen.timeline) timeline.stop();
  if (line.role !== role) {
    const next = await load(role);
    if (!current()) return;
    line = next;
  }
  const times = line.stops.map((s) => s.at);
  for (const k of ["at", "from"]) if (state[k] && !times.includes(state[k])) state[k] = null;  // not an instant of this role
  if (state.at === times[times.length - 1]) state.at = null;
  const ctx = {
    session, state: { ...state }, role, who: role || session.login, stops: line.stops, more: line.more, activity: line.activity, set, go, current,
    overview() {
      const k = JSON.stringify([role, state.at]);
      if (!overviews.has(k)) { const p = api.overview(role, state.at); overviews.set(k, p); p.catch(() => overviews.delete(k)); }
      return overviews.get(k);
    },
  };
  if (screen.timeline) timeline.draw(ctx);
  await screen.show(ctx);
  if (current()) document.body.dataset.ready = String(mine);  // tests wait until this is what was asked for
}

async function load(role) {
  const next = { role, stops: [], more: false, activity: null };
  if (!session.has_past) return next;
  try {
    const r = await api.timeline(role);
    next.stops = stopsOf(r.events);
    next.more = r.more;
  } catch { return next; }  // this role may open no instant
  api.activity(role).then((a) => {  // the bars come later: the graph does not wait for them
    next.activity = a;
    if (line === next && !$("time").hidden && timeline.ctx) { timeline.ctx.activity = a; timeline.draw(timeline.ctx); }
  }).catch(() => {});
  return next;
}

function search() {
  const list = el("div", { id: "found", hidden: true, role: "listbox" }), input = el("input", { id: "find", type: "search", placeholder: t("app.search"), "aria-label": t("app.search"), autocomplete: "off" });
  let wait, asked = 0;
  const close = () => { list.hidden = true; };
  const ask = async () => {
    const q = input.value.trim(), mine = ++asked;
    if (!q) { close(); return; }
    try {
      const { found } = await api.search(roleNow(), state.at, state.known, q);
      if (mine !== asked) return;
      list.replaceChildren(...(found.length ? found.map((v) => el("button", { role: "option", onclick: () => { close(); input.value = ""; go({ view: "explore", node: `${v.label}|${v.key}`, mode: null }); } }, el("b", {}, v.text), el("span", { class: "muted" }, `${v.label} ${v.key}`)))
        : [muted(t("app.search_none"))]));
    } catch (e) { if (mine === asked) list.replaceChildren(fail(e)); }
    list.hidden = false;
  };
  input.addEventListener("input", () => { clearTimeout(wait); wait = setTimeout(ask, 200); });
  const box = el("div", { class: "find" }, icon("search"), input, list);
  box.addEventListener("keydown", (e) => {
    const items = [...list.querySelectorAll("button")], i = items.indexOf(document.activeElement);
    if (e.key === "Escape") { close(); input.focus(); }
    if (e.key === "Enter" && document.activeElement === input && items[0] && !list.hidden) items[0].click();
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); (items[i + (e.key === "ArrowDown" ? 1 : -1)] || input).focus(); }
  });
  document.addEventListener("pointerdown", (e) => { if (!box.contains(e.target)) close(); });
  return box;
}

function shell(info) {
  $("skip").textContent = t("app.skip");
  const role = el("select", { id: "role", onchange: (e) => go({ role: e.target.value === (session.start_as || "") ? null : e.target.value, known: null }) },
    session.roles.map((r) => el("option", { value: r }, r)), STATIC && session.roles.length ? null : el("option", { value: "" }, t("app.login_option", { login: session.login })));
  $("top").replaceChildren(el("a", { class: "brand", href: "#explore" }, "governed-ontology"), START ? el("a", { class: "pill", id: "graph-name", href: HOME, title: t("start.home") }, session.graph) : el("span", { class: "pill", id: "graph-name" }, session.graph),
    el("label", { class: "lens" }, el("span", {}, t("app.view_as")), role), search(), el("span", { class: "grow" }), el("span", { id: "tour-open" }), STATIC ? el("span", { class: "pill sample" }, t(info.sample_loads ? "app.sample" : "app.copy")) : el("span", { class: "muted", id: "who" }, t("app.signed_in", { login: session.login })), TEAM ? signOut() : "");
  $("nav").setAttribute("aria-label", t("nav.label"));
  $("nav").replaceChildren(...Object.keys(SCREENS).map((v) => el("a", { href: `#${v}`, "data-view": v, onclick: (e) => {
    if (e.metaKey || e.ctrlKey || e.shiftKey) return;
    e.preventDefault();
    if (state.view !== v) go({ view: v, node: null, from: v === "explore" || v === "changes" ? state.from : null });
  } }, t(`nav.${v}`))), el("p", { class: "muted small" }, t("app.readonly")));
}

async function start() {
  if (TEAM === "out") { signIn(); return; }
  if (START) {
    try {
      const at = await starting.state();
      if (!at.graph || location.hash === HOME) { home(at); return; }
    } catch (e) { $("main").replaceChildren(el("div", { class: "page" }, fail(e))); return; }
  }
  try {
    [session, info] = await Promise.all([api.session(), staticInfo()]);
  } catch (e) { $("main").replaceChildren(el("div", { class: "page" }, fail(e))); return; }
  shell(info);
  if (session.applied_version === null && !session.roles.length) { $("main").replaceChildren(el("div", { class: "page" }, shapeIcon(0, false), el("p", {}, t("app.no_spec")))); return; }
  state = parse();
  addEventListener("hashchange", () => { if (START && location.hash === HOME) { location.reload(); return; } state = parse(); render(); });
  addEventListener("popstate", () => { state = parse(); render(); });
  addEventListener("resize", () => { if (!$("time").hidden && timeline.ctx) timeline.draw(timeline.ctx); });
  if (info.tour) tour($("tour"), $("tour-open"), info.tour, (patch) => go({ ...EMPTY, ...patch }), !location.hash && !location.search);
  render();
}
start();
