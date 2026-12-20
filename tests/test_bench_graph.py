"""The graph comparison agrees with the scored benchmark it is drawn from."""

import importlib.util
import json
from pathlib import Path

BENCH = Path(__file__).parent.parent / "bench"


def load():
    spec = importlib.util.spec_from_file_location("graph_compare", BENCH / "graph_compare.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_edge_counts_match_the_scored_summary(tmp_path):
    gc = load()
    per_db = gc.main(BENCH / "results", tmp_path)
    two = BENCH / "results" / "summary-naming-auto_ontology.json"
    summary = json.loads((two if two.exists() else BENCH / "results" / "summary.json").read_text(encoding="utf-8"))
    ours, theirs = summary["arms"]["naming"], summary["arms"]["auto_ontology"]
    total = {k: sum(c[k] for c in per_db.values()) for k in next(iter(per_db.values()))}
    assert total["both"] + total["ours"] == ours["tp"]
    assert total["both"] + total["theirs"] == theirs["tp"]
    assert total["both"] + total["ours"] + total["theirs"] + total["missed"] == ours["tp"] + ours["fn"]
    assert total["wrong_ours"] == ours["fp"] and total["wrong_theirs"] == theirs["fp"]
    assert sorted(p.stem for p in (tmp_path / "graphs").glob("*.svg")) == sorted(summary["dbs"])
    for name in ("agreement", "recall_scatter", "agreement_per_db"):
        assert (tmp_path / f"{name}.svg").read_text(encoding="utf-8").startswith("<svg")


def test_every_edge_is_drawn_once(tmp_path):
    gc = load()
    rows = gc.compare(BENCH / "results", "codebase_community")
    svg = gc.graph_svg("codebase_community", rows)
    assert svg.count("<path d=\"M ") == len(rows)  # arrow markers use "M0,0"
    # a key from a table to itself (posts.parentid) is drawn as a loop, not a zero-length line
    assert any(r["child"] == r["parent"] for r in rows)
