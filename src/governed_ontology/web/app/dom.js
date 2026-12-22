import { t } from "./strings.js";

const NS = "http://www.w3.org/2000/svg";

function fill(e, attrs, kids) {
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k === "style") for (const [p, x] of Object.entries(v)) e.style.setProperty(p, x);  // the policy refuses style=""
    else e.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat(3)) if (k !== null && k !== undefined && k !== false) e.append(k instanceof Node ? k : String(k));
  return e;
}
export const el = (tag, attrs, ...kids) => fill(document.createElement(tag), attrs, kids);
export const S = (tag, attrs, ...kids) => fill(document.createElementNS(NS, tag), attrs, kids);
export const $ = (id) => document.getElementById(id);

export const tag = (text, kind = "off") => el("span", { class: `tag ${kind}` }, text);
export const muted = (...kids) => el("div", { class: "muted" }, ...kids);
export const note = (...kids) => el("div", { class: "note" }, ...kids);
export const fail = (e) => el("div", { class: "err", role: "alert" }, e.message || String(e));
export const loading = () => el("div", { class: "muted loading", role: "status" }, t("app.loading"));

export function table(head, rows, cls = "") {
  return el("div", { class: "scroll" }, el("table", { class: cls },
    el("thead", {}, el("tr", {}, head.map((h) => el("th", { class: h?.num ? "num" : null, scope: "col" }, h?.t ?? h)))),
    el("tbody", {}, rows)));
}
export const row = (...cells) => el("tr", {}, cells.map((c) => (c instanceof Element && c.tagName === "TD" ? c : el("td", {}, c))));
export const num = (v) => el("td", { class: "num" }, v ?? "–");
export const show = (v) => (v === null || v === undefined ? t("app.none") : typeof v === "object" ? JSON.stringify(v) : String(v));

export function rowsTable(rows) {
  const cols = rows.length ? Object.keys(rows[0]) : [];
  return table(cols, rows.map((r) => row(...cols.map((c) => el("pre", {}, show(r[c]))))));
}

export function icon(name) {
  const paths = {
    lock: ["M4.5 7V5a3.5 3.5 0 0 1 7 0v2", "M3 7h10v7H3z"], close: ["M4 4l8 8M12 4l-8 8"], search: ["M7 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8", "M10 10l4 4"],
    play: ["M5 3l8 5-8 5z"], pause: ["M5 3v10M11 3v10"], prev: ["M10 3L5 8l5 5"], next: ["M6 3l5 5-5 5"], plus: ["M8 3v10M3 8h10"], minus: ["M3 8h10"],
    check: ["M3 8.5l3.5 3.5L13 4.5"], warn: ["M8 2.5l6 11H2z", "M8 7v3M8 11.8v.1"],
  };
  return S("svg", { viewBox: "0 0 16 16", class: "icon", "aria-hidden": "true" }, paths[name].map((d) => S("path", { d })));
}

// ------------------------------------------------------------------ labels
// Colours in a fixed order, so a label keeps its colour whatever the role sees; each also has its own shape
export const COLORS = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#6a4ce2"];
export const OTHER = "#7d8683";
export const SHAPES = ["ellipse", "round-rectangle", "diamond", "hexagon", "round-triangle", "pentagon", "octagon"];

export function shapeIcon(i, on = true) {
  const f = { fill: on ? COLORS[i] || OTHER : "none", stroke: on ? COLORS[i] || OTHER : "#8b9390", "stroke-width": 1.5 };
  const poly = {
    2: "8,1 15,8 8,15 1,8", 3: "4,2 12,2 15.5,8 12,14 4,14 0.5,8", 4: "8,2 15,14 1,14", 5: "8,1 15,6.5 12.5,14.5 3.5,14.5 1,6.5",
    6: "5,1 11,1 15,5 15,11 11,15 5,15 1,11 1,5",
  }[Math.min(i, 6)];
  return S("svg", { viewBox: "0 0 16 16", class: "shape", "aria-hidden": "true" }, i === 0 ? S("circle", { cx: 8, cy: 8, r: 6.5, ...f })
    : i === 1 ? S("rect", { x: 1.5, y: 3, width: 13, height: 10, rx: 3, ...f }) : S("polygon", { points: poly, "stroke-linejoin": "round", ...f }));
}

// ------------------------------------------------------------------- times
export const full = (at) => (at ? at.slice(0, 19).replace("T", " ").replace(/ 00:00:00$/, "") : "–");
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function day(at, others = []) {
  if (!at) return t("app.now");
  const [y, m, d] = at.slice(0, 10).split("-");
  const same = others.some((o) => o !== at && o.slice(0, 10) === at.slice(0, 10));
  const years = new Set(others.map((o) => o.slice(0, 4)));
  return `${MONTHS[m - 1]} ${+d}${years.size > 1 || !others.length ? `, ${y}` : ""}${same ? ` ${at.slice(11, 16)}` : ""}`;
}
