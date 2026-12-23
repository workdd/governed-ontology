// The timeline under the graph: one stop per load or tag, a handle to read the graph as of a stop, a second one to
// compare with, and a bar per load for what it changed.
import { $, S, day, el, full, icon } from "./dom.js";
import { STATIC } from "./api.js";
import { brisk } from "./diff.js";
import { t } from "./strings.js";

const STEP = 46, SIDE = 48, LINE = 60, BAR = 40;

/** The instants to stop at, oldest first: every load and tag. Approvals and applies change no row. */
export function stopsOf(events) {
  const stops = new Map();
  for (const e of [...events].reverse()) {
    if (e.kind !== "load" && e.kind !== "tag") continue;
    const s = stops.get(e.as_of) || { at: e.as_of, tags: [], load: null, whole: true };
    if (e.kind === "tag") s.tags.push(e); else s.load = e;
    s.whole = s.whole && e.whole !== false;
    stops.set(e.as_of, s);
  }
  return [...stops.values()].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
}

export class Timeline {
  constructor(root, change) {
    this.root = root;
    this.change = change;  // ({at, from, known}) => void; at null is the latest stop
    this.timer = null;
  }
  stop() { clearInterval(this.timer); this.timer = null; }

  draw(ctx) {
    this.ctx = ctx;
    const { stops, session, state, more } = ctx;
    if (!session.has_past || stops.length < 2) {
      this.stop();
      this.root.replaceChildren(el("div", { class: "timenote" }, el("b", {}, t("time.title")), " ",
        t(!session.has_past ? "time.no_past" : stops.length ? "time.one" : "time.none")));
      return;
    }
    const last = stops.length - 1, times = stops.map((s) => s.at);
    this.at = state.at ? Math.max(0, times.indexOf(state.at)) : last;
    this.from = state.from ? times.indexOf(state.from) : -1;
    this.names = times.map((x) => day(x, times));
    const button = (name, ic, act, off) => el("button", { onclick: act, disabled: off, "aria-label": t(`time.${name}`), title: t(`time.${name}`) }, icon(ic));
    const known = el("select", { id: "known", title: STATIC ? t("time.fixed") : t("time.known_help"), disabled: STATIC || this.from >= 0,
      onchange: (e) => this.change({ known: e.target.value || null }) },
      el("option", { value: "" }, t("time.known_now")),
      stops.filter((s) => s.load?.loaded_at).slice(1).reverse().map((s) => el("option", { value: s.load.loaded_at }, t("time.known_before", { at: day(s.at, times) }))));
    known.value = state.known || "";
    const showing = this.at === last ? t("time.latest") : full(stops[this.at].at);
    const bar = el("div", { class: "timebar" }, el("b", {}, t("time.title")),
      button("prev", "prev", () => this.move(-1), this.at === 0), button(this.timer ? "pause" : "play", this.timer ? "pause" : "play", () => this.play()),
      button("next", "next", () => this.move(1), this.at === last),
      el("button", { id: "compare-toggle", class: this.from >= 0 ? "on" : null, "aria-pressed": String(this.from >= 0), onclick: () => this.toggle() },
        t(this.from >= 0 ? "time.compare_off" : "time.compare")),
      el("span", { class: "muted", id: "time-now" }, this.from >= 0 ? `${t("time.from", { at: full(stops[this.from].at) })}. ` : "", t("time.showing", { at: showing }),
        stops[this.at].whole ? "" : `, ${t("time.thinned")}`),
      el("span", { class: "grow" }), el("label", { class: "muted" }, t("time.known"), " ", known), el("span", { class: "muted" }, t("app.utc")));
    const keep = this.root.querySelector(".track")?.scrollLeft, focused = document.activeElement?.closest?.("#time [role=slider]")?.dataset.end;
    this.track = el("div", { class: "track" }, this.svg());
    this.root.replaceChildren(bar, this.track, more ? el("div", { class: "muted small" }, t("time.older")) : "");
    this.track.scrollLeft = keep ?? this.track.scrollWidth;
    const x = this.x(this.at), view = this.track;
    if (x < view.scrollLeft + SIDE || x > view.scrollLeft + view.clientWidth - SIDE) view.scrollLeft = x - view.clientWidth / 2;
    if (focused) this.root.querySelector(`[data-end=${focused}]`)?.focus();
  }

  x(i) { return SIDE + i * this.gap; }

  svg() {
    const { stops, activity } = this.ctx, n = stops.length;
    const W = Math.max(this.root.clientWidth - 36, SIDE * 2 + (n - 1) * STEP);
    this.gap = (W - 2 * SIDE) / (n - 1);
    const svg = S("svg", { width: W, height: 116, viewBox: `0 0 ${W} 116` });
    if (this.from >= 0) {
      const [a, b] = [this.x(this.from), this.x(this.at)].sort((p, q) => p - q);
      svg.append(S("rect", { x: a, y: 6, width: b - a, height: 80, class: "range" }));
    }
    svg.append(S("line", { x1: this.x(0) - 18, x2: this.x(n - 1) + 18, y1: LINE, y2: LINE, class: "axis" }));
    const of = new Map((activity?.loads || []).map((l) => [Date.parse(l.as_of), l]));
    const sum = (l) => l.added + l.removed + l.changed;
    const most = Math.max(1, ...[...of.values()].filter((l) => Date.parse(l.as_of) !== Date.parse(stops[0].at)).map(sum));
    const wide = Math.min(18, this.gap * 0.4), every = Math.ceil(52 / this.gap);
    stops.forEach((s, i) => {
      const x = this.x(i), l = of.get(Date.parse(s.at)), g = S("g", { class: "stop" });
      if (l && sum(l)) {
        const cut = sum(l) > most, unit = BAR / (cut ? sum(l) : most);
        let y = LINE - 7;
        for (const k of ["changed", "added", "removed"]) {
          if (!l[k]) continue;
          const h = Math.max(1, l[k] * unit);
          g.append(S("rect", { x: x - wide / 2, y: y - h, width: wide, height: h, rx: 1.5, class: k }));
          y -= h + 1;
        }
        if (l.changed && this.gap >= 40) g.append(S("text", { x: x + wide / 2 + 3, y: LINE - 8, class: "count changed" }, `~${brisk(l.changed)}`));
        if (cut) g.append(S("path", { d: `M${x - wide / 2 - 3} ${LINE - 24}l${wide + 6} -5v4l${-wide - 6} 5z`, class: "break" }));  // taller than drawn
        g.append(S("title", {}, t("time.bar", { at: this.names[i], ...l })));
      }
      g.append(S("circle", { cx: x, cy: LINE, r: 4, class: s.load ? "dot" : "dot only" }));
      if ((n - 1 - i) % every === 0 && i !== this.at && i !== this.from) g.append(S("text", { x, y: LINE + 20, "text-anchor": "middle", class: "date" }, this.names[i]));
      if (s.tags.length) {
        const name = s.tags.map((e) => e.name).join(", "), text = name.length > 12 ? `${name.slice(0, 11)}…` : name, w = 12 + 6.3 * text.length;
        const left = x + w > W;
        g.append(S("path", { d: `M${x} ${LINE}V8h${left ? -w : w}v15h${left ? w : -w}`, class: "flag" }),
          S("text", { x: x + (left ? -w / 2 : w / 2), y: 19, "text-anchor": "middle", class: "flagtext" }, text), S("title", {}, s.tags.map((e) => (e.note ? `${e.name}: ${e.note}` : e.name)).join("\n")));
      }
      svg.append(g, S("rect", { x: x - this.gap / 2, y: 0, width: this.gap, height: 90, class: "hit", "data-stop": i }));
    });
    const handle = (i, end) => {
      const x = this.x(i), name = i === n - 1 && end === "at" ? `${this.names[i]}, ${t("time.latest")}` : this.names[i], w = Math.max(64, 12 + 6.6 * name.length);
      const bx = Math.min(Math.max(x, w / 2 + 2), W - w / 2 - 2);
      return S("g", { class: `handle ${end}`, role: "slider", tabindex: 0, "data-end": end, "aria-label": t(end === "at" ? "time.slider" : "time.slider_from"),
        "aria-valuemin": 0, "aria-valuemax": n - 1, "aria-valuenow": i, "aria-valuetext": name, onkeydown: (e) => this.key(e, end) },
      S("line", { x1: x, x2: x, y1: 4, y2: 90 }), S("rect", { x: bx - w / 2, y: 88, width: w, height: 22, rx: 5 }),
      S("text", { x: bx, y: 103, "text-anchor": "middle" }, name));
    };
    if (this.from >= 0) svg.append(handle(this.from, "from"));
    svg.append(handle(this.at, "at"));
    svg.addEventListener("pointerdown", (e) => this.drag(e, svg));
    return svg;
  }

  drag(e, svg) {
    const stopAt = (ev) => {
      const x = ev.clientX - svg.getBoundingClientRect().left;
      return Math.min(this.ctx.stops.length - 1, Math.max(0, Math.round((x - SIDE) / this.gap)));
    };
    const end = e.target.closest(".handle")?.dataset.end || "at";
    this.stop();
    const first = stopAt(e);
    let was = this[end];
    if (first !== was && !e.target.closest(".handle")) { this.set(end, first); was = first; }
    const move = (ev) => { const i = stopAt(ev); if (i !== was) { was = i; this.set(end, i); } };
    const up = () => { removeEventListener("pointermove", move); removeEventListener("pointerup", up); removeEventListener("pointercancel", up); };
    addEventListener("pointermove", move); addEventListener("pointerup", up); addEventListener("pointercancel", up);
    e.preventDefault();
    this.root.querySelector(`[data-end=${end}]`)?.focus();
  }

  key(e, end) {
    const last = this.ctx.stops.length - 1;
    const to = { ArrowLeft: this[end] - 1, ArrowDown: this[end] - 1, ArrowRight: this[end] + 1, ArrowUp: this[end] + 1, Home: 0, End: last }[e.key];
    if (to === undefined) return;
    e.preventDefault();
    this.stop();
    if (to >= 0 && to <= last) this.set(end, to);
  }

  set(end, i) {
    const { stops } = this.ctx, last = stops.length - 1;
    this[end] = i;
    this.change(end === "from" ? { from: stops[i].at } : { at: i === last ? null : stops[i].at });
  }
  move(by) { this.stop(); this.set("at", this.at + by); }
  toggle() {
    const { stops } = this.ctx;
    this.stop();
    if (this.from >= 0) this.change({ from: null });
    else if (this.at > 0) this.change({ from: stops[this.at - 1].at, known: null });
    else this.change({ from: stops[0].at, at: stops.length > 2 ? stops[1].at : null, known: null });
  }
  play() {
    if (this.timer) { this.stop(); this.draw(this.ctx); return; }
    const last = this.ctx.stops.length - 1;
    this.timer = setInterval(() => {
      if (this.at >= this.ctx.stops.length - 1) { this.stop(); this.draw(this.ctx); return; }
      this.set("at", this.at + 1);
    }, 1500);
    if (this.at === last) this.set("at", 0); else this.set("at", this.at + 1);
  }
}

export const timeRoot = () => $("time");
