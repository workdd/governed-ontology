// governed-ontology start --tokens: a person's key becomes a session of this browser.
import { team } from "./api.js";
import { $, el, fail, muted } from "./dom.js";
import { t } from "./strings.js";

export function signIn() {
  const said = el("div", { role: "status" }), button = el("button", { class: "primary" }, t("team.sign_in"));
  const key = el("input", { name: "key", type: "password", autocomplete: "current-password", spellcheck: "false", required: true });
  const form = el("form", { onsubmit: async (e) => {
    e.preventDefault();
    button.disabled = true;
    button.textContent = t("team.signing_in");
    said.replaceChildren();
    try { await team.signIn(key.value); location.reload(); return; } catch (x) { said.replaceChildren(fail(x)); }
    button.disabled = false;
    button.textContent = t("team.sign_in");
    key.select();
  } }, el("div", { class: "fields one" }, el("label", {}, t("team.key"), key)), muted(t("team.help")), el("div", { class: "row" }, button), said);
  document.body.dataset.view = "start";
  document.title = `${t("team.title")} · governed-ontology`;
  $("skip").textContent = t("app.skip");
  $("top").replaceChildren(el("span", { class: "brand" }, "governed-ontology"));
  $("main").replaceChildren(el("div", { class: "home" }, el("h1", {}, t("team.title")), el("p", { class: "lead" }, t("team.lead")), form));
  document.body.dataset.ready = "1";
  key.focus();
}
export const signOut = () => el("button", { type: "button", id: "sign-out", onclick: async () => {
  await team.signOut();
  history.replaceState(null, "", location.pathname);
  location.reload();
} }, t("team.sign_out"));
