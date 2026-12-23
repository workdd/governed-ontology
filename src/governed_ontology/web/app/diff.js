// How a change looks and reads, the same in the graph, the charts, the chips and the lists.
import { el, show } from "./dom.js";
import { t } from "./strings.js";

export const KINDS = ["added", "changed", "removed"];
export const SIGN = { added: "+", changed: "~", removed: "−" };
export const TAG = { added: "ok", changed: "chg", removed: "bad" };
export const COLOR = { added: "#2f7d4f", changed: "#86198f", removed: "#b42318" };  // as in app.css; none is a label's colour

/** The sign of a change in a list, with its name for a screen reader. */
export const mark = (change) => el("b", { class: `mark ${change}`, title: t(`explore.${change}`) }, el("span", { "aria-hidden": "true" }, SIGN[change]), el("span", { class: "sr" }, t(`explore.${change}`)));

const short = (v, most = 18) => { const s = show(v); return s.length > most ? `${s.slice(0, most - 1)}…` : s; };

/** The fields of a change with their old and new values; for a link that leads elsewhere now, also its ends, by name. */
export function fieldsOf(x, name) {
  const moved = x.was_from ? [["from", x.was_from, x.from], ["to", x.was_to, x.to]].filter(([, a, b]) => a.join("|") !== b.join("|")) : [];
  return { ...Object.fromEntries(moved.map(([k, a, b]) => [t(`explore.end_${k}`), [name(a), name(b)]])), ...x.fields };
}

/** What changed, in a few words: the first field, and how many more there are. */
export function saying(fields) {
  const all = Object.entries(fields || {});
  if (!all.length) return "";
  const [name, [a, b]] = all[0];
  return `${short(name)}: ${short(a)} → ${short(b)}${all.length > 1 ? `  +${all.length - 1}` : ""}`;
}

/** The value before or after of the first field that changed, and how many more there are. */
export function was(fields, after) {
  const all = Object.entries(fields || {});
  return all.length ? `${short(all[0][0])}: ${short(all[0][1][after ? 1 : 0])}${all.length > 1 ? `  +${all.length - 1}` : ""}` : "";
}

/** Buttons with the number of changes of each kind; pressing one leaves only that kind. */
export function chips(totals, only, pick) {
  return KINDS.filter((k) => totals[k]).map((k) => el("button", { class: `chip kind ${k}`, "data-kind": k, "aria-pressed": String(only === k), title: t("explore.only", { kind: t(`explore.${k}`) }),
    onclick: () => pick(only === k ? null : k) }, `${SIGN[k]} ${totals[k].toLocaleString("en-US")} ${t(`explore.${k}`)}`));
}

/** A count short enough to stand beside a bar. */
export const brisk = (n) => (n < 1000 ? String(n) : n < 999_500 ? `${Math.round(n / 1000)}k` : `${Math.round(n / 1e6)}M`);
