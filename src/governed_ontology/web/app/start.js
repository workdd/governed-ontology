// governed-ontology start, before a graph is open: connect, pick a graph, or build one after seeing who will read it.
import { starting } from "./api.js";
import { $, day, el, fail, muted, row, table, tag } from "./dom.js";
import { t } from "./strings.js";

export const HOME = "#start";
const DEMO = "https://workdd.github.io/governed-ontology/demo/", SAMPLE = "docker compose up";
let turn = 0;

function show(title, ...kids) {
  document.body.dataset.view = "start";
  document.title = `${title} · governed-ontology`;
  $("skip").textContent = t("app.skip");
  $("top").replaceChildren(el("a", { class: "brand", href: HOME }, "governed-ontology"));
  $("time").hidden = true;
  const heading = el("h1", { tabindex: "-1" }, title);
  $("main").replaceChildren(el("div", { class: "home" }, heading, ...kids));
  document.body.dataset.ready = String(++turn);
}
function leave() {  // the graph is open on the server: load the app on it
  history.pushState(null, "", "#explore");
  location.reload();
}
/** A button that runs one request at a time and says below itself what went wrong. */
function action(text, run, attrs = {}) {
  const said = el("div", { role: "status" });
  const button = el("button", { type: "button", ...attrs, onclick: async () => {
    button.disabled = true;
    said.replaceChildren();
    try { await run(); } catch (e) { said.replaceChildren(fail(e)); }
    button.disabled = false;
  } }, text);
  return [button, said];
}
function command(text) {
  const copy = el("button", { type: "button", onclick: async () => { await navigator.clipboard.writeText(text); copy.textContent = t("app.copied"); } }, t("app.clipboard"));
  return el("div", { class: "command" }, el("pre", {}, text), copy);
}

export function home(state) {
  addEventListener("popstate", () => location.reload(), { once: true });
  if (state.build && (state.build.running || state.build.error)) building(state.build);
  else if (state.connected) graphs(state);
  else connect(state);
}

function connect(state) {
  const input = (name, attrs = {}) => el("label", {}, t(`start.${name}`), el("input", { name, autocomplete: "off", spellcheck: "false", ...attrs }));
  const said = el("div", { role: "status" }, state.trouble ? fail(new Error(state.trouble)) : null);
  const button = el("button", { class: "primary" }, t("start.connect"));
  const form = el("form", { onsubmit: async (e) => {
    e.preventDefault();
    button.disabled = true;
    button.textContent = t("start.connecting");
    said.replaceChildren();
    try {
      const next = await starting.connect(Object.fromEntries(new FormData(form)));
      form.reset();
      if (next.graph) leave(); else graphs(next);
    } catch (x) { said.replaceChildren(fail(x)); }
    button.disabled = false;
    button.textContent = t("start.connect");
  } }, el("div", { class: "fields" }, input("host", { placeholder: "localhost" }), input("port", { placeholder: "5432", inputmode: "numeric" })),
  inputs(input("database"), input("user"), input("password", { type: "password" })), muted(t("start.memory")), el("div", { class: "row" }, button), said);
  show(t("start.title_connect"), el("p", { class: "lead" }, t("start.connect_lead")), form,
    el("h2", {}, t("start.sample")), el("p", {}, t("start.sample_text"), " ", el("a", { href: DEMO, target: "_blank", rel: "noreferrer" }, t("start.sample_link")), "."), command(SAMPLE));
  form.elements.host.focus();
}
const inputs = (...list) => el("div", { class: "fields three" }, list);

function graphs(state) {
  const list = state.graphs.map((g) => {
    const [button, said] = action(t("start.open"), async () => { await starting.open(g.graph); leave(); });
    return row(el("b", {}, g.graph), `v${g.version}`, day(g.applied_at), el("td", { class: "act" }, button, said));
  });
  const schemas = state.schemas.map((s) => {
    const [button, said] = action(t("start.preview"), async () => preview(await starting.preview(s.schema, free(s.schema, state)), state));
    return row(el("b", {}, s.schema), s.tables, el("td", { class: "act" }, button, said));
  });
  const [off, said] = action(t("start.disconnect"), async () => { history.replaceState(null, "", HOME); connect(await starting.disconnect()); });
  show(t("start.title"), el("div", { class: "row" }, el("span", { class: "muted" }, t("start.connected", state.where)), off), said,
    state.trouble ? fail(new Error(state.trouble)) : null,
    el("h2", {}, t("start.graphs")), list.length ? table([t("start.graph"), t("start.version"), t("start.applied"), ""], list) : muted(t("start.no_graphs")),
    el("h2", {}, t("start.schemas")), schemas.length ? [el("p", { class: "lead" }, t("start.schemas_lead")), table([t("start.schema"), t("start.tables"), ""], schemas)] : muted(t("start.no_schemas")));
}
/** A graph name for a schema that no graph or schema here has. */
function free(schema, state) {
  const taken = [...state.graphs.map((g) => g.graph), ...state.schemas.map((s) => s.schema)], base = `${schema.replace(/\W/g, "_").replace(/^(?=\d)/, "_")}_graph`;
  let name = base;
  for (let i = 2; taken.includes(name); i++) name = `${base}${i}`;
  return name;
}

function preview(plan, state) {
  const reads = (role) => plan.labels.filter((l) => l.readers.includes(role)).map((l) => l.label).join(", ");
  const people = (p) => (p.logins.length ? [p.logins.join(", "), p.more ? ` ${t("start.more", { n: p.more })}` : null] : muted(t("start.nobody")));
  const name = el("input", { value: plan.graph, id: "graph", spellcheck: "false", autocomplete: "off" });
  const describe = plan.model ? el("input", { type: "checkbox", checked: true }) : null;
  const [button, said] = action(t("start.build"), async () => {
    const wanted = name.value.trim(), now = wanted === plan.graph ? plan : await starting.preview(plan.schema, wanted);
    building((await starting.build({ id: now.id, describe: !!describe?.checked })).build);
  }, { class: "primary", id: "build" });
  show(t("start.preview_title", plan),
    el("h2", {}, t("start.readers")), plan.people.length ? [el("p", { class: "lead" }, t("start.readers_lead")),
      table([t("start.role"), t("start.people"), t("start.labels")], plan.people.map((p) => row(el("b", {}, p.role), el("div", {}, people(p)), reads(p.role))))] : el("div", { class: "err" }, t("start.no_readers")),
    el("h2", {}, t("start.makes")), table([t("start.label"), t("start.kind"), t("start.table")],
      plan.labels.map((l) => row(el("b", {}, l.label), l.kind === "vertex" ? t("start.node") : t("start.link", l), l.table))),
    plan.notes.length ? el("details", {}, el("summary", {}, t("start.notes"), ` (${plan.notes.length})`), el("ul", {}, plan.notes.map((n) => el("li", {}, n)))) : null,
    el("p", {}, t("start.changes", plan)),
    plan.lacks ? [el("div", { class: "note" }, t("start.lacks", { right: plan.lacks })), command(plan.command)] : [
      el("div", { class: "row" }, el("label", { for: "graph" }, t("start.name")), name),
      describe ? el("label", { class: "row" }, describe, t("start.describe", plan)) : null],
    el("div", { class: "row" }, plan.lacks ? null : button, el("button", { type: "button", onclick: () => graphs(state) }, t("start.back"))), plan.lacks ? null : said);
  $("main").scrollTop = 0;
}

async function building(build) {
  const draw = () => {
    const at = build.steps.indexOf(build.step), over = !build.running && !build.error;
    const step = (s, i) => {
      const is = over || i < at ? "done" : i > at ? "waiting" : build.error ? "error" : "now";
      return el("li", { class: is }, t(`start.step_${s}`), tag(t(`start.${is}`), { done: "ok", error: "bad", now: "info" }[is] || "off"));
    };
    show(t(over ? "start.built" : build.error ? "start.failed" : "start.building", build), el("ol", { class: "steps-list", "aria-live": "polite" }, build.steps.map(step)),
      build.error ? [fail(new Error(build.error)), el("div", { class: "row" }, el("button", { type: "button", onclick: async () => graphs(await starting.state()) }, t("start.back")))] : null,
      over ? el("button", { class: "primary", id: "open", onclick: leave }, t("start.open_built", build)) : null);
  };
  draw();
  while (build.running) {
    await new Promise((go) => setTimeout(go, 500));
    const before = build.step;
    try { build = (await starting.state()).build || { ...build, running: false }; } catch { build = { ...build, running: false, error: t("start.ends") }; }
    if (build.step !== before || !build.running) draw();
  }
}
