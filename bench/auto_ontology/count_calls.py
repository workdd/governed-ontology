"""Fill llm_calls in Auto Ontology .meta.json files from the model proxy's call log.

For runs where Auto Ontology ran on another machine: its wrapper records each database's
start and end time (t0, t1) instead of counting calls, and the proxy log stamps every
call with t. Only one database runs at a time, so the chat calls between t0 and t1 are its calls.

    python bench/auto_ontology/count_calls.py CALL_LOG RESULTS_DIR/auto_ontology
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main() -> None:
    log, folder = Path(sys.argv[1]), Path(sys.argv[2])
    chats = [r["t"] for r in map(json.loads, log.read_text(encoding="utf-8").splitlines()) if r.get("kind") == "chat" and "t" in r]
    for meta in sorted(folder.glob("*.meta.json")):
        m = json.loads(meta.read_text(encoding="utf-8"))
        if "t0" not in m:
            continue
        m["llm_calls"] = sum(m["t0"] <= t <= m["t1"] for t in chats)
        tmp = meta.with_suffix(".tmp")  # replace in one step: an interrupted run leaves the old file whole
        tmp.write_text(json.dumps(m) + "\n", encoding="utf-8")
        tmp.replace(meta)
        print(f"{meta.name.removesuffix('.meta.json')}: {m['llm_calls']} LLM calls, {m['seconds']}s")


if __name__ == "__main__":
    main()
