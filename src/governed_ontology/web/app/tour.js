// A short walk through a demo: each step shows one view of the app and says what to look at.
// The views come with the demo's data (static.json), the texts from strings.js.
import { el, icon } from "./dom.js";
import { t } from "./strings.js";

const KEY = "governed-ontology-tour";
const seen = () => { try { return localStorage.getItem(KEY) === "1"; } catch { return false; } };  // storage may be off
const remember = () => { try { localStorage.setItem(KEY, "1"); } catch { /* the tour is offered again */ } };

/** Draw the tour in BOX, with a button to open it in SLOT. first: the visitor came to the demo itself, not to a linked view. */
export function tour(box, slot, views, go, first) {
  const close = () => { remember(); box.hidden = true; slot.hidden = false; slot.firstChild.focus(); };
  const draw = (i) => {
    const last = i === views.length - 1;
    box.setAttribute("aria-label", t("tour.label"));
    box.replaceChildren(el("div", { class: "say", "aria-live": "polite" }, el("h2", {}, t(`tour.title_${i + 1}`)), el("p", {}, t(`tour.text_${i + 1}`))),
      el("div", { class: "steps" }, el("span", { class: "muted" }, t("tour.step", { n: i + 1, all: views.length })),
        i ? el("button", { onclick: () => show(i - 1) }, t("tour.back")) : "",
        el("button", { class: "primary", id: "tour-next", onclick: () => (last ? close() : show(i + 1)) }, t(last ? "tour.done" : "tour.next")),
        el("button", { class: "quiet", "aria-label": t("tour.close"), title: t("tour.close"), onclick: close }, icon("close"))));
    box.hidden = false;
    slot.hidden = true;
  };
  const show = (i) => { draw(i); box.querySelector("#tour-next").focus(); go(views[i]); };
  slot.append(el("button", { onclick: () => show(0) }, t("tour.open")));
  if (first && !seen()) draw(0);
}
