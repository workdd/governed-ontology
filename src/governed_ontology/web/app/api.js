// The app's questions to the server. A static copy (dashboard --export) has the answers to some of
// them as files in data/, and works out the rest from those.
import { t } from "./strings.js";

export const STATIC = document.documentElement.dataset.static === "1";
export const START = document.documentElement.dataset.start === "1";  // governed-ontology start
export const TEAM = document.documentElement.dataset.team;  // governed-ontology start --tokens: in or out
const HEADERS = { "X-Governed-Ontology": "1" };
const files = new Map();

async function read(res) {
  if (res.status === 401) { location.reload(); await new Promise(() => {}); }  // the session ended: the page asks for the key
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || res.statusText || t("app.failed"));
  return body;
}
async function get(name, params = {}) {
  const p = new URLSearchParams(Object.entries(params).filter(([, v]) => v !== null && v !== undefined && v !== ""));
  return read(await fetch(`api/${name}${[...p].length ? `?${p}` : ""}`, { headers: HEADERS }));
}
async function post(name, body) {
  return read(await fetch(`api/${name}`, {
    method: "POST", headers: { ...HEADERS, "Content-Type": "application/json" }, body: JSON.stringify(body),
  }));
}
function file(name) {
  if (!files.has(name)) {
    files.set(name, fetch(`data/${name}.json`).then((res) => {
      if (!res.ok) throw new Error(t("app.not_in_copy"));
      return res.json();
    }));
    files.get(name).catch(() => files.delete(name));
  }
  return files.get(name);
}

const live = {
  session: () => get("session"),
  overview: (role, at) => get("overview", { role, as_of: at }),
  timeline: (role) => get("timeline", { role }),
  activity: (role) => get("activity", { role }),
  graph: (role, at, known) => get("graph", { role, as_of: at, known_at: known }),
  node: (role, at, known, label, key) => get("node", { role, as_of: at, known_at: known, label, key }),
  neighbours: (role, at, known, label, key) => get("neighbours", { role, as_of: at, known_at: known, label, key }),
  search: (role, at, known, q) => get("search", { role, as_of: at, known_at: known, q }),
  changes: (role, from, to) => get("changes", { role, from, to }),
  history: (role) => get("history", { role }),
  access: (role, at) => get("access", { role, as_of: at }),
  loadChanges: (role) => get("load-changes", { role }),
  matrix: (roles, at, audit) => get("matrix", { roles: roles.join(","), as_of: at, audit: audit ? "1" : "" }),
  versions: () => get("versions"),
  diff: (from, to) => get("diff", { from, to }),
  loads: () => get("loads"),
  scenarios: () => get("scenarios"),
  compare: (i, body) => post("compare", body),
  query: (body) => post("query", body),
};

// ------------------------------------------------------------- static copy
const of = (role) => (role ? `-${role}` : "");
const unique = (list) => [...new Set(list)];
async function instants(role) {
  return unique((await file(`timeline${of(role)}`)).events.map((e) => e.as_of));
}
async function pairs(role) {  // what --export compared: loads and tags, newest first
  return unique((await file(`timeline${of(role)}`)).events.filter((e) => e.kind === "load" || e.kind === "tag").map((e) => e.as_of));
}
async function dated(name, role, at) {
  if (!at) return file(`${name}${of(role)}-now`);
  const i = (await instants(role)).indexOf(at);
  if (i < 0) throw new Error(t("app.not_in_copy"));
  return file(`${name}${of(role)}-${i}`);
}
const graphFile = (role, at) => dated("graph", role, at);
const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);

async function historyOf(role, label, key) {
  const loads = unique((await file(`timeline${of(role)}`)).events.filter((e) => e.kind === "load").map((e) => e.as_of)).reverse();
  const events = [];
  let last = null;
  for (const at of loads) {
    const v = (await graphFile(role, at)).graph.vertices.find((x) => x.label === label && x.key === key) || null;
    if (v && !last) events.push({ at, change: "added" });
    else if (!v && last) events.push({ at, change: "removed" });
    else if (v && !same(v.properties, last.properties)) {
      const fields = {};
      for (const k of Object.keys({ ...last.properties, ...v.properties })) {
        if (!same(last.properties[k], v.properties[k])) fields[k] = [last.properties[k], v.properties[k]];
      }
      events.push({ at, change: "changed", fields });
    }
    last = v;
  }
  return { events: events.reverse(), partial: (await file(`timeline${of(role)}`)).more };
}

const fixed = {
  session: () => file("session"),
  overview: (role, at) => (at ? dated("overview", role, at) : file(`overview${of(role)}`)),
  timeline: (role) => file(`timeline${of(role)}`),
  activity: (role) => file(`activity${of(role)}`),
  graph: graphFile,
  async node(role, at, known, label, key) {
    const g = await graphFile(role, at);
    return { vertex: g.graph.vertices.find((v) => v.label === label && v.key === key) || null, history: await historyOf(role, label, key) };
  },
  async neighbours(role, at, known, label, key) {
    const { graph } = await graphFile(role, at);
    const me = (end) => end[0] === label && end[1] === key;
    const edges = graph.edges.filter((e) => me(e.from) || me(e.to));
    const near = new Set([`${label}|${key}`, ...edges.flatMap((e) => [e.from.join("|"), e.to.join("|")])]);
    return { graph: { vertices: graph.vertices.filter((v) => near.has(`${v.label}|${v.key}`)), edges, truncated: [] } };
  },
  async search(role, at, known, q) {
    const { graph } = await graphFile(role, at), low = q.toLowerCase();
    return { found: graph.vertices.filter((v) => v.text.toLowerCase().includes(low) || v.key.toLowerCase().includes(low)).slice(0, 20) };
  },
  async changes(role, from, to) {
    const list = await pairs(role), i = list.indexOf(from), j = to ? list.indexOf(to) : 0;
    if (i < 0 || j < 0) throw new Error(t("app.not_in_copy"));
    return file(`changes${of(role)}-${Math.max(i, j)}-${Math.min(i, j)}`);
  },
  history: (role) => file(`history${of(role)}`),
  access: (role, at) => dated("access", role, at),
  loadChanges: (role) => file(`load-changes${of(role)}`),
  async matrix(roles, at, audit, viewer) {  // a past instant is counted among those of the role looking
    if (!at) return file(audit ? "matrix-audit" : "matrix");
    const m = await dated("matrix", viewer, at);
    return audit ? m : { ...m, audit: null, audit_error: null };
  },
  versions: () => file("versions"),
  diff: (from, to) => file(`diff-${from}-${to}`),
  loads: (role) => file(`loads${of(role)}`),
  scenarios: () => file("scenarios"),
  compare: (i) => file(`compare-${i}`),
  query: () => Promise.reject(new Error(t("app.not_in_copy"))),
};

export const starting = {
  state: () => get("start"), connect: (body) => post("connect", body), disconnect: () => post("disconnect", {}),
  open: (graph) => post("open", { graph }), preview: (schema, graph) => post("preview", { schema, graph }), build: (body) => post("build", body),
};
export const team = { signIn: (key) => post("login", { key }), signOut: () => post("logout", {}) };
export const api = STATIC ? fixed : live;
export const staticInfo = () => (STATIC ? file("static") : Promise.resolve({}));
