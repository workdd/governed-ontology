"""Score every arm against the BIRD declared foreign keys and draw the charts.

Only databases that every arm finished without errors are scored, so all arms share one
denominator; the rest are listed under "excluded" in summary.json.

A relation counts as column pairs (child.col, parent.col); a composite foreign
key gives one pair per column. Direction is ignored, because Auto Ontology may
store a link from either side. Declared foreign keys are an incomplete ground
truth: a real but undeclared relation counts against precision for every arm.

    python bench/score.py RESULTS_DIR   ->  RESULTS_DIR/summary.json, bench/*.svg
    python bench/score.py RESULTS_DIR --arms naming,auto_ontology   ->  RESULTS_DIR/summary-naming-auto_ontology.json,
        for the databases the named arms finished (no charts here: graph_compare.py draws these two arms)
Generated: do not edit the SVGs by hand.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ARMS = [("naming", "governed: LLM naming"), ("judge", "governed: LLM naming + LLM judge"),
        ("propose", "governed: --llm-propose"), ("auto_ontology", "NVIDIA Auto Ontology")]
COLORS = {"precision": "#4C78A8", "recall": "#F58518", "f1": "#54A24B"}


def pairs(rels: list[dict]) -> set[frozenset]:
    out = set()
    for r in rels:
        for c, p in zip(r["columns"], r["parent_columns"]):
            out.add(frozenset({(r["child"], c), (r["parent"], p)}))
    return out


def ao_relations(path: Path) -> list[dict]:
    d = json.loads(path.read_text(encoding="utf-8"))
    rels = []
    for f in d.get("fks", []) + d.get("semantic_fks", []):
        (_, t1, c1), (_, t2, c2) = f["src"].split(".", 2), f["dst"].split(".", 2)
        rels.append({"child": t1, "columns": [c1], "parent": t2, "parent_columns": [c2]})
    return rels


def _finished(results: Path, arm: str, db: str) -> bool:
    """A run counts when its result exists, completed without errors and, for Auto Ontology, has its metadata."""
    f = results / arm / f"{db}.json"
    if not f.exists():
        return False
    if arm == "auto_ontology":
        return (results / arm / f"{db}.meta.json").exists()
    return not json.loads(f.read_text(encoding="utf-8")).get("errors")


def score(results: Path, arms: list[str] | None = None) -> dict:
    arms = arms or [k for k, _ in ARMS]
    all_dbs = sorted(p.stem for p in (results / "truth").glob("*.json"))
    # Score every arm on the same databases: those every arm finished.
    dbs = [db for db in all_dbs if all(_finished(results, arm, db) for arm in arms)]
    summary: dict = {"dbs": dbs, "excluded": [db for db in all_dbs if db not in dbs], "arms": {}}
    for arm in arms:
        tp = fp = fn = calls = 0
        secs = 0.0
        per_db = {}
        done = True
        for db in dbs:
            truth = pairs(json.loads((results / "truth" / f"{db}.json").read_text(encoding="utf-8")))
            if arm == "auto_ontology":
                f = results / arm / f"{db}.json"
                if not f.exists():
                    done = False
                    continue
                meta = json.loads((results / arm / f"{db}.meta.json").read_text(encoding="utf-8"))
                got, c, s = pairs(ao_relations(f)), meta["llm_calls"], meta["seconds"]
            else:
                f = results / arm / f"{db}.json"
                if not f.exists():
                    done = False
                    continue
                d = json.loads(f.read_text(encoding="utf-8"))
                got, c, s = pairs(d["relations"]), d["llm_calls"], d["seconds"]
            a, b, m = len(got & truth), len(got - truth), len(truth - got)
            tp, fp, fn, calls, secs = tp + a, fp + b, fn + m, calls + c, secs + s
            per_db[db] = {"tp": a, "fp": b, "fn": m, "recall": a / len(truth) if truth else None}
        if not per_db:
            continue
        p = tp / (tp + fp) if tp + fp else 0.0
        r = tp / (tp + fn) if tp + fn else 0.0
        summary["arms"][arm] = {"precision": p, "recall": r, "f1": 2 * p * r / (p + r) if p + r else 0.0,
                                "tp": tp, "fp": fp, "fn": fn, "llm_calls": calls, "seconds": round(secs, 1),
                                "complete": done, "per_db": per_db}
    return summary


def bars_svg(summary: dict) -> str:
    arms = [(k, label) for k, label in ARMS if k in summary["arms"]]
    w, h, left, top, gw = 760, 340, 60, 40, 170
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" font-family="Helvetica, Arial, sans-serif" font-size="12">',
           f'<rect width="{w}" height="{h}" fill="#fff"/>',
           f'<text x="{left}" y="22" font-size="14" font-weight="bold">Relation discovery on BIRD dev ({len(summary["dbs"])} databases, declared FKs as truth)</text>']
    base = h - 70
    for i in range(0, 101, 25):
        y = base - i * 2.2
        out.append(f'<line x1="{left}" y1="{y}" x2="{w - 20}" y2="{y}" stroke="#eee"/><text x="{left - 8}" y="{y + 4}" text-anchor="end" fill="#666">{i}%</text>')
    for j, (k, label) in enumerate(arms):
        x0 = left + 20 + j * gw
        for m, metric in enumerate(("precision", "recall", "f1")):
            v = summary["arms"][k][metric]
            bh = v * 220
            x = x0 + m * 42
            out.append(f'<rect x="{x}" y="{base - bh}" width="36" height="{bh}" fill="{COLORS[metric]}"/>')
            out.append(f'<text x="{x + 18}" y="{base - bh - 4}" text-anchor="middle">{v * 100:.0f}</text>')
        out.append(f'<text x="{x0 + 60}" y="{base + 18}" text-anchor="middle">{label}</text>')
        a = summary["arms"][k]
        out.append(f'<text x="{x0 + 60}" y="{base + 34}" text-anchor="middle" fill="#666">{a["llm_calls"]} LLM calls, {a["seconds"]:.0f}s</text>')
    lx = left
    for metric, color in COLORS.items():
        out.append(f'<rect x="{lx}" y="{h - 18}" width="12" height="12" fill="{color}"/><text x="{lx + 16}" y="{h - 8}">{metric}</text>')
        lx += 90
    out.append(f'<text x="{w - 20}" y="{h - 8}" text-anchor="end" fill="#999">generated by bench/score.py; do not edit</text>')
    out.append("</svg>")
    return "\n".join(out)


def recall_svg(summary: dict) -> str:
    arms = [(k, label) for k, label in ARMS if k in summary["arms"]]
    dbs = summary["dbs"]
    palette = ["#9ecae1", "#6baed6", "#3182bd", "#F58518"]
    rowh, left, top = 26, 190, 50
    w, h = 760, top + rowh * len(dbs) + 50
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" font-family="Helvetica, Arial, sans-serif" font-size="12">',
           f'<rect width="{w}" height="{h}" fill="#fff"/>',
           f'<text x="20" y="22" font-size="14" font-weight="bold">Recall of declared foreign keys per database</text>']
    bw = (w - left - 40) / 100
    for i, db in enumerate(dbs):
        y = top + i * rowh
        out.append(f'<text x="{left - 8}" y="{y + 15}" text-anchor="end">{db}</text>')
        for j, (k, _) in enumerate(arms):
            r = summary["arms"][k]["per_db"].get(db, {}).get("recall")
            if r is None:
                continue
            out.append(f'<rect x="{left}" y="{y + 2 + j * 5}" width="{r * 100 * bw}" height="5" fill="{palette[j]}"/>')
    lx = 20
    for j, (_, label) in enumerate(arms):
        out.append(f'<rect x="{lx}" y="{h - 22}" width="12" height="12" fill="{palette[j]}"/><text x="{lx + 16}" y="{h - 12}">{label}</text>')
        lx += 185
    out.append("</svg>")
    return "\n".join(out)


def main() -> None:
    results = Path(sys.argv[1])
    picked = sys.argv[3].split(",") if sys.argv[2:3] == ["--arms"] else None
    # in ARMS order, so --arms b,a writes the same file as --arms a,b
    arms = [k for k, _ in ARMS if k in picked] if picked else None
    if picked and len(arms) != len(set(picked)):
        sys.exit(f"unknown arm in {picked}; arms are {[k for k, _ in ARMS]}")
    s = score(results, arms)
    name = "summary.json" if arms is None else f"summary-{'-'.join(arms)}.json"
    (results / name).write_text(json.dumps(s, indent=1), encoding="utf-8")
    if arms is None:
        here = Path(__file__).parent
        (here / "relations.svg").write_text(bars_svg(s), encoding="utf-8")
        (here / "recall_per_db.svg").write_text(recall_svg(s), encoding="utf-8")
    print(f"{len(s['dbs'])} databases scored, {len(s['excluded'])} excluded")
    for k, label in ARMS:
        if k in s["arms"]:
            a = s["arms"][k]
            print(f"{label:30} P {a['precision']:.2f} R {a['recall']:.2f} F1 {a['f1']:.2f} "
                  f"tp {a['tp']} fp {a['fp']} fn {a['fn']} calls {a['llm_calls']} {a['seconds']}s"
                  + ("" if a["complete"] else " (incomplete)"))


if __name__ == "__main__":
    main()
