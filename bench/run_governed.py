"""Run governed-ontology relation inference on the loaded BIRD databases.

Arms:
  naming   init --llm-naming            an LLM reads the naming conventions once, then value inclusion
  judge    init --llm-naming --llm      as naming, and an LLM judges name-less candidates
  propose  init --llm-propose           an LLM proposes relations per table

The LLM goes through an OpenAI-compatible endpoint (the same local proxy the
auto-ontology run uses), with the prompts and schemas of governed_ontology.judge.

naming-cc and judge-cc run the same arms through the package's own ClaudeNamer and
ClaudeJudge with the claude-code backend (`--llm-backend claude-code`): the local
`claude` CLI and its login, no proxy.

    python bench/run_governed.py DSN_WITHOUT_DBNAME OUT_DIR ARM [db ...]
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import httpx

from governed_ontology import db, infer, introspect
from governed_ontology.infer import Options, Proposal, Verdict
from governed_ontology.judge import (NAMING_SCHEMA, NAMING_SYSTEM, PROPOSE_SCHEMA, PROPOSE_SYSTEM, SCHEMA, SYSTEM,
                                     naming_prompt, parse_naming, prompt, propose_prompt)

ENDPOINT = "http://127.0.0.1:8899/v1/chat/completions"


class Proxy:
    def __init__(self) -> None:
        self.calls = 0
        self.http = httpx.Client(timeout=900)

    def ask(self, system: str, user: str, schema: dict) -> dict:
        self.calls += 1
        r = self.http.post(ENDPOINT, json={
            "model": "openai/claude",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}},
        })
        r.raise_for_status()
        return json.loads(r.json()["choices"][0]["message"]["content"])


class ProxyJudge:
    def __init__(self, proxy: Proxy) -> None:
        self.proxy = proxy

    def judge(self, c, child, parent, samples) -> Verdict:
        try:
            d = self.proxy.ask(SYSTEM, prompt(c, child, parent, samples), SCHEMA)
            return Verdict(bool(d["related"]), float(d["confidence"]), str(d["reason"]), "claude-via-proxy")
        except Exception as e:  # noqa: BLE001
            return Verdict(False, 0.0, f"not judged ({type(e).__name__})", "claude-via-proxy", True)


class ProxyProposer:
    name = "claude-via-proxy"

    def __init__(self, proxy: Proxy) -> None:
        self.proxy = proxy

    def propose(self, child, tables, samples) -> list[Proposal]:
        d = self.proxy.ask(PROPOSE_SYSTEM, propose_prompt(child, tables, samples), PROPOSE_SCHEMA)
        return [Proposal(list(r["columns"]), str(r["parent_table"]), list(r["parent_columns"]),
                         max(0.0, min(1.0, float(r["confidence"]))), str(r["reason"])) for r in d["relations"]]


class CountingClient:
    """A ClaudeCodeClient that counts calls, for the -cc arms."""

    def __init__(self) -> None:
        from governed_ontology.judge import ClaudeCodeClient
        self.inner = ClaudeCodeClient()
        self.calls = 0
        self.beta = self
        self.messages = self

    def create(self, **kw):
        self.calls += 1
        return self.inner.create(**kw)


def run_cc(dsn: str, name: str, arm: str) -> dict:
    from governed_ontology.judge import ClaudeJudge, ClaudeNamer
    client = CountingClient()
    opts = Options()
    if arm == "judge-cc":
        opts.judge = ClaudeJudge(client=client)
    t = time.time()
    with db.connect(f"{dsn}/bird_{name}") as conn:
        tables = introspect.read_tables(conn, "public")
        try:
            raw = ClaudeNamer(client=client).read(tables)
        except RuntimeError as e:
            return {"db": name, "arm": arm, "relations": [], "naming": None, "llm_calls": client.calls,
                    "seconds": round(time.time() - t, 1), "errors": [f"naming failed ({e})"]}
        opts.naming, dropped = raw.cleaned(tables)
        opts.errors += [f"naming: dropped {d}" for d in dropped]
        naming = opts.naming.to_dict()
        cands = infer.infer(conn, "public", tables, opts)
    failed = [f"{c.child}.{c.column} -> {c.parent}: {c.verdict.reason}" for c in cands
              if c.verdict is not None and c.verdict.failed]
    found = [{"child": c.child, "columns": list(c.columns), "parent": c.parent,
              "parent_columns": list(c.parent_columns), "method": c.method} for c in cands if c.accepted]
    return {"db": name, "arm": arm, "relations": found, "naming": naming, "llm_calls": client.calls,
            "seconds": round(time.time() - t, 1), "errors": opts.errors + failed}


def run(dsn: str, name: str, arm: str) -> dict:
    if arm in ("naming-cc", "judge-cc"):
        return run_cc(dsn, name, arm)
    if arm not in ("naming", "judge", "propose"):
        raise SystemExit(f"unknown arm {arm}")
    proxy = Proxy()
    opts = Options()
    if arm == "judge":
        opts.judge = ProxyJudge(proxy)
    elif arm == "propose":
        opts.proposer = ProxyProposer(proxy)
    t = time.time()
    naming = None
    with db.connect(f"{dsn}/bird_{name}") as conn:
        tables = introspect.read_tables(conn, "public")
        if arm in ("naming", "judge"):
            try:
                raw = parse_naming(proxy.ask(NAMING_SYSTEM, naming_prompt(tables), NAMING_SCHEMA), "claude-via-proxy")
            except Exception as e:  # noqa: BLE001 - a failed naming call is an error, not empty conventions
                return {"db": name, "arm": arm, "relations": [], "naming": None, "llm_calls": proxy.calls,
                        "seconds": round(time.time() - t, 1), "errors": [f"naming failed ({type(e).__name__})"]}
            opts.naming, dropped = raw.cleaned(tables)
            opts.errors += [f"naming: dropped {d}" for d in dropped]
            naming = opts.naming.to_dict()
        cands = infer.infer(conn, "public", tables, opts)
    # a judge call that failed is not a "no": record it so score.py leaves the database out
    failed = [f"{c.child}.{c.column} -> {c.parent}: {c.verdict.reason}" for c in cands
              if c.verdict is not None and c.verdict.failed]
    found = [{"child": c.child, "columns": list(c.columns), "parent": c.parent,
              "parent_columns": list(c.parent_columns), "method": c.method} for c in cands if c.accepted]
    return {"db": name, "arm": arm, "relations": found, "naming": naming, "llm_calls": proxy.calls,
            "seconds": round(time.time() - t, 1), "errors": opts.errors + failed}


def main() -> None:
    dsn, out, arm = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
    names = sys.argv[4:] or sorted(p.stem for p in (out / "truth").glob("*.json"))
    (out / arm).mkdir(parents=True, exist_ok=True)
    for name in names:
        res = run(dsn, name, arm)
        (out / arm / f"{name}.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
        print(f"{arm} {name}: {len(res['relations'])} relations, {res['llm_calls']} LLM calls, {res['seconds']}s")


if __name__ == "__main__":
    main()
