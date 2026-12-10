"""Draw, edge by edge, which declared foreign keys governed-ontology and Auto Ontology found.

Both tools run on the same BIRD dev databases with their foreign keys dropped; the
declared keys are the truth. governed-ontology is the `--llm-naming` arm.

    python bench/graph_compare.py RESULTS_DIR
        ->  bench/agreement.svg       counts per database: found by both, by one, by neither
        ->  bench/graphs/<db>.svg     the table graph with every edge coloured by who found it

Generated: do not edit the SVGs by hand.
"""

from __future__ import annotations

import json
import math
import sys
from html import escape
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from score import ao_relations  # noqa: E402

OURS, THEIRS = "naming", "auto_ontology"
KINDS = [  # key, legend, colour, dashed
    ("both", "found by both", "#2e7d32", False),
    ("ours", "governed-ontology only", "#1f6feb", False),
    ("theirs", "Auto Ontology only", "#8e44ad", False),
    ("missed", "missed by both", "#9e9e9e", True),
    ("wrong", "not a declared key (wrong)", "#d62728", True),
]
COLOR = {k: c for k, _, c, _ in KINDS}
DASH = {k: d for k, _, _, d in KINDS}
FONT = 'font-family="Helvetica, Arial, sans-serif"'
FADE = ' opacity="0.45"'  # kept out of the f-strings: Python 3.11 refuses reused quotes inside them
DASHED = ' stroke-dasharray="6 4"'


def edges(rels: list[dict]) -> dict[frozenset, tuple]:
    """Column pair -> (child, column, parent, parent column); direction is ignored when comparing."""
    out = {}
    for r in rels:
        for c, p in zip(r["columns"], r["parent_columns"]):
            out.setdefault(frozenset({(r["child"], c), (r["parent"], p)}), (r["child"], c, r["parent"], p))
    return out


def compare(results: Path, db: str) -> list[dict]:
    """Every edge of the truth or of either tool, with who found it."""
    truth = edges(json.loads((results / "truth" / f"{db}.json").read_text()))
    ours = edges(json.loads((results / OURS / f"{db}.json").read_text())["relations"])
    theirs = edges(ao_relations(results / THEIRS / f"{db}.json"))
    out = []
    for key in sorted(truth.keys() | ours.keys() | theirs.keys(), key=lambda k: sorted(k)):
        o, t = key in ours, key in theirs
        if key in truth:
            kind = "both" if o and t else "ours" if o else "theirs" if t else "missed"
        else:
            kind = "wrong"
        child, col, parent, pcol = truth.get(key) or ours.get(key) or theirs[key]
        out.append({"kind": kind, "child": child, "column": col, "parent": parent, "parent_column": pcol,
                    "by": [n for n, hit in (("governed", o), ("Auto Ontology", t)) if hit]})
    return out


def counts(rows: list[dict]) -> dict:
    c = {k: sum(r["kind"] == k for r in rows) for k, *_ in KINDS}
    c["wrong_ours"] = sum(r["kind"] == "wrong" and "governed" in r["by"] for r in rows)
    c["wrong_theirs"] = sum(r["kind"] == "wrong" and "Auto Ontology" in r["by"] for r in rows)
    return c


def agreement_svg(per_db: dict[str, dict], calls: dict[str, int]) -> str:
    total = {k: sum(c[k] for c in per_db.values()) for k in next(iter(per_db.values()))}
    truth_n = sum(total[k] for k in ("both", "ours", "theirs", "missed"))
    w, left, right, rowh = 900, 190, 240, 26
    bar = w - left - right
    top = 150
    h = top + rowh * len(per_db) + 60
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" {FONT} font-size="12">',
         f'<rect width="{w}" height="{h}" fill="#fff"/>',
         f'<text x="20" y="24" font-size="15" font-weight="bold">Which declared foreign keys each tool found '
         f'({truth_n} keys in {len(per_db)} BIRD dev databases)</text>']
    # The headline: all keys in one bar.
    x = left
    o.append(f'<text x="{left - 10}" y="62" text-anchor="end" font-weight="bold">all databases</text>')
    for k, *_ in KINDS[:4]:
        n = total[k]
        if n:
            bw = n / truth_n * bar
            o.append(f'<rect x="{x:.1f}" y="46" width="{bw:.1f}" height="24" fill="{COLOR[k]}"'
                     f'{FADE if DASH[k] else ""}/>')
            if bw > 18:
                o.append(f'<text x="{x + bw / 2:.1f}" y="63" text-anchor="middle" fill="#fff" font-weight="bold">{n}</text>')
            x += bw
    ours_n, theirs_n = total["both"] + total["ours"], total["both"] + total["theirs"]
    o.append(f'<text x="{left + bar + 12}" y="56" fill="#1f6feb">governed: {ours_n}/{truth_n} found, '
             f'{total["wrong_ours"]} wrong</text>')
    o.append(f'<text x="{left + bar + 12}" y="72" fill="#8e44ad">Auto Ontology: {theirs_n}/{truth_n} found, '
             f'{total["wrong_theirs"]} wrong</text>')
    o.append(f'<text x="{left}" y="92" fill="#555">LLM calls: governed {calls[OURS]}, Auto Ontology {calls[THEIRS]} '
             f'(Auto Ontology also writes terms, metrics and descriptions with them)</text>')
    o.append(f'<text x="{left}" y="{top - 14}" font-weight="bold">per database (one square per key)</text>'
             f'<text x="{left + bar + 12}" y="{top - 14}" font-weight="bold">wrong edges</text>')
    cell = 12
    for i, (db, c) in enumerate(per_db.items()):
        y = top + i * rowh
        o.append(f'<text x="{left - 10}" y="{y + 10}" text-anchor="end">{escape(db)}</text>')
        x = left
        for k, *_ in KINDS[:4]:
            for _ in range(c[k]):
                o.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="2" fill="{COLOR[k]}"'
                         f'{FADE if DASH[k] else ""}/>')
                x += cell + 3
        o.append(f'<text x="{left + bar + 12}" y="{y + 10}">'
                 f'<tspan fill="#1f6feb">governed {c["wrong_ours"]}</tspan>, '
                 f'<tspan fill="#8e44ad">Auto Ontology {c["wrong_theirs"]}</tspan></text>')
    lx, ly = 20, h - 22
    for k, label, colour, dashed in KINDS[:4]:
        o.append(f'<rect x="{lx}" y="{ly - 10}" width="12" height="12" rx="2" fill="{colour}"'
                 f'{FADE if dashed else ""}/><text x="{lx + 17}" y="{ly}">{label}</text>')
        lx += 30 + 7 * len(label)
    o.append(f'<text x="{w - 12}" y="{h - 6}" text-anchor="end" fill="#999" font-size="10">'
             f'generated by bench/graph_compare.py; do not edit</text></svg>')
    return "\n".join(o)


def _box(cx: float, cy: float, hw: float, hh: float, tx: float, ty: float) -> tuple[float, float]:
    """Where the line from the box centre towards (tx, ty) leaves the box."""
    dx, dy = tx - cx, ty - cy
    if not dx and not dy:
        return cx, cy
    s = min(hw / abs(dx) if dx else math.inf, hh / abs(dy) if dy else math.inf)
    return cx + dx * s, cy + dy * s


def graph_svg(db: str, rows: list[dict]) -> str:
    tables = sorted({r["child"] for r in rows} | {r["parent"] for r in rows})
    n = len(tables)
    w = 900
    rx, ry = 340, max(170, 28 * n)
    cx, cy = w / 2, ry + 110
    h = int(cy + ry + 130)
    hh = 15
    # The table with the most edges sits in the middle; the rest go round it.
    degree = {t: sum(t in (r["child"], r["parent"]) for r in rows) for t in tables}
    hub = max(tables, key=lambda t: (degree[t], t)) if n > 3 else None
    ring = [t for t in tables if t != hub]
    pos = {t: (cx + rx * math.cos(2 * math.pi * i / len(ring) - math.pi / 2),
               cy + ry * math.sin(2 * math.pi * i / len(ring) - math.pi / 2)) for i, t in enumerate(ring)}
    if hub:
        pos[hub] = (cx, cy)
    hw = {t: 7 + 3.6 * len(t) for t in tables}
    c = counts(rows)
    o = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" {FONT} font-size="11">',
         f'<rect width="{w}" height="{h}" fill="#fff"/><defs>']
    for k, *_ in KINDS:
        o.append(f'<marker id="m-{k}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" '
                 f'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="{COLOR[k]}"/></marker>')
    o.append("</defs>")
    o.append(f'<text x="20" y="26" font-size="15" font-weight="bold">{escape(db)}: declared foreign keys, '
             f'coloured by which tool found them</text>')
    o.append(f'<text x="20" y="46" fill="#555">governed-ontology found {c["both"] + c["ours"]}, Auto Ontology '
             f'{c["both"] + c["theirs"]}, of {c["both"] + c["ours"] + c["theirs"] + c["missed"]}. '
             f'Wrong edges: governed {c["wrong_ours"]}, Auto Ontology {c["wrong_theirs"]}. '
             f'Arrows point from the referencing column to the key.</text>')
    groups: dict[tuple, list[dict]] = {}
    for r in rows:
        groups.setdefault(tuple(sorted((r["child"], r["parent"]))), []).append(r)
    labels = []
    for (a, b), rs in groups.items():
        for j, r in enumerate(rs):
            k = r["kind"]
            style = (f'fill="none" stroke="{COLOR[k]}" stroke-width="{2.2 if k != "missed" else 1.6}" '
                     f'marker-end="url(#m-{k})"' + (DASHED if DASH[k] else ""))
            tip = (f'{r["child"]}.{r["column"]} -> {r["parent"]}.{r["parent_column"]}: '
                   + {"wrong": "not declared, proposed by " + " and ".join(r["by"])}.get(k, dict(
                       (x, y) for x, y, *_ in KINDS)[k]))
            text = r["column"] + ("" if k != "wrong" else f' ({" + ".join("G" if b_ == "governed" else "AO" for b_ in r["by"])})')
            if a == b:  # a key into the same table: a loop above the box
                x, y = pos[a]
                lift = 44 + 30 * j
                top = y - hh
                o.append(f'<path d="M {x - 16:.1f} {top:.1f} C {x - 34:.1f} {top - lift:.1f}, {x + 34:.1f} '
                         f'{top - lift:.1f}, {x + 16:.1f} {top:.1f}" {style}><title>{escape(tip)}</title></path>')
                labels.append((x, top - lift * 0.75 - 4, text, k, tip))
                continue
            (x1, y1), (x2, y2) = pos[r["child"]], pos[r["parent"]]
            off = (j - (len(rs) - 1) / 2) * 46
            if (r["child"], r["parent"]) != (a, b):
                off = -off  # keep the offset on the same side whichever way the edge points
            d = math.hypot(x2 - x1, y2 - y1)
            mx, my = (x1 + x2) / 2 - (y2 - y1) / d * off, (y1 + y2) / 2 + (x2 - x1) / d * off
            sx, sy = _box(x1, y1, hw[r["child"]] + 2, hh + 2, mx, my)
            ex, ey = _box(x2, y2, hw[r["parent"]] + 4, hh + 4, mx, my)
            o.append(f'<path d="M {sx:.1f} {sy:.1f} Q {mx:.1f} {my:.1f} {ex:.1f} {ey:.1f}" {style}>'
                     f'<title>{escape(tip)}</title></path>')
            labels.append((0.25 * sx + 0.5 * mx + 0.25 * ex, 0.25 * sy + 0.5 * my + 0.25 * ey + 4, text, k, tip))
    for x, y, text, k, tip in labels:  # over the lines
        o.append(f'<text x="{x:.1f}" y="{y:.1f}" text-anchor="middle" fill="{COLOR[k]}" stroke="#fff" '
                 f'stroke-width="4" paint-order="stroke">{escape(text)}<title>{escape(tip)}</title></text>')
    for t, (x, y) in pos.items():  # last, so no edge or label hides a table name
        o.append(f'<rect x="{x - hw[t]:.1f}" y="{y - hh:.1f}" width="{2 * hw[t]:.1f}" height="{2 * hh}" rx="6" '
                 f'fill="#f6f6f4" stroke="#37352f"/><text x="{x:.1f}" y="{y + 4:.1f}" text-anchor="middle" '
                 f'font-size="12" font-weight="bold">{escape(t)}</text>')
    lx, ly = 20, h - 40
    for k, label, colour, dashed in KINDS:
        o.append(f'<line x1="{lx}" y1="{ly}" x2="{lx + 26}" y2="{ly}" stroke="{colour}" stroke-width="2.2"'
                 f'{DASHED if dashed else ""}/>'
                 f'<text x="{lx + 32}" y="{ly + 4}">{label} ({c[k]})</text>')
        lx += 50 + 6 * len(label)
    o.append(f'<text x="20" y="{h - 16}" fill="#555">Wrong edges are marked G (governed-ontology) or AO '
             f'(Auto Ontology) after the column name.</text>')
    o.append(f'<text x="{w - 12}" y="{h - 6}" text-anchor="end" fill="#999" font-size="10">'
             f'generated by bench/graph_compare.py; do not edit</text></svg>')
    return "\n".join(o)


def main(results: Path, out: Path = Path(__file__).parent) -> dict[str, dict]:
    summary = json.loads((results / "summary.json").read_text())
    per_db = {}
    (out / "graphs").mkdir(exist_ok=True)
    for db in summary["dbs"]:
        rows = compare(results, db)
        per_db[db] = counts(rows)
        (out / "graphs" / f"{db}.svg").write_text(graph_svg(db, rows))
    calls = {a: summary["arms"][a]["llm_calls"] for a in (OURS, THEIRS)}
    (out / "agreement.svg").write_text(agreement_svg(per_db, calls))
    return per_db


if __name__ == "__main__":
    for db, c in main(Path(sys.argv[1])).items():
        print(f"{db:26} both {c['both']:2} ours {c['ours']:2} theirs {c['theirs']:2} missed {c['missed']:2} "
              f"wrong ours {c['wrong_ours']} theirs {c['wrong_theirs']}")
