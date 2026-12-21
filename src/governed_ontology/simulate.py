"""Preview who would gain or lose which rows if a proposed spec were applied.

Both the approved and the proposed spec are applied to throwaway graphs, loaded from one snapshot
of the source, and read as each role, all in one transaction that is rolled back. So the preview
uses the same policy code and data as a real apply, and leaves the live graph, its grants and
the governance tables as they were. A neo4j store spec is simulated in the plain PostgreSQL store,
which can be rolled back: no Neo4j database, role or user is touched.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

import psycopg

from . import backend, db
from . import source as source_mod
from .spec import Spec
from .sqltext import qi


def _throwaway(spec: Spec, graph: str) -> Spec:
    s = Spec.from_dict(spec.to_dict())
    s.graph = graph
    if s.store == "neo4j":
        # the neo4j store writes outside this transaction, so its graphs are simulated in plain PostgreSQL
        # tables: the row policies there decide visibility as Neo4j's compiled privileges do, with
        # membership read now, as the next apply would compile it
        s.store = "postgres"
    for l in s.labels.values():
        l.renamed_from = None  # nothing to rename in a fresh graph
    return s


def _visible(conn: psycopg.Connection, b, spec: Spec, role: str, at: datetime) -> dict[str, set[str] | None]:
    """_key of every row of each label the role may read at `at`; None for a label it has no grant on."""
    out: dict[str, set[str] | None] = {}
    for name in spec.labels:
        table = f"{qi(spec.graph)}.{qi(name)}"
        if not conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, table)).fetchone()[0]:
            out[name] = None
            continue
        with conn.transaction(), db.as_role(conn, role, at.isoformat()):
            out[name] = {k for (k,) in conn.execute(f"SELECT {b.dialect.prop('_key')} FROM {table}")}
    return out


def simulate(conn: psycopg.Connection, source: psycopg.Connection, approved: Spec | None, proposed: Spec,
             roles: list[str]) -> dict[str, Any]:
    """Per role and label: rows visible under the approved and the proposed spec, and how many are gained and lost.

    A role the login cannot act as is reported with status "unknown", never as seeing nothing.
    """
    tag = uuid.uuid4().hex[:8]
    specs = {"approved": _throwaway(approved, f"gosim_{tag}_a") if approved else None,
             "proposed": _throwaway(proposed, f"gosim_{tag}_b")}
    seen: dict[str, dict[str, dict[str, set[str] | None]]] = {"approved": {}, "proposed": {}}
    status: dict[str, str] = {}
    with conn.transaction() as tx:
        at = conn.execute("SELECT now()").fetchone()[0]
        with source_mod.snapshot(source):  # one snapshot for both
            for s in specs.values():
                if s is None:
                    continue
                b = backend.for_spec(conn, s)
                b.apply(s)
                b.load(source, s, at)
        for role in roles:
            try:
                with conn.transaction(), db.as_role(conn, role):
                    pass
            except psycopg.Error as e:
                status[role] = f"unknown: cannot act as this role ({e.diag.message_primary})"
                continue
            status[role] = "ok"
            for which, s in specs.items():
                if s is not None:
                    seen[which][role] = _visible(conn, backend.for_spec(conn, s), s, role, at)
        raise psycopg.Rollback(tx)

    out: dict[str, Any] = {"graph": proposed.graph, "as_of": at.isoformat(),
                           "approved_version": approved.version if approved else None,
                           "proposed_version": proposed.version, "roles": {}}
    renamed = {l.name: l.renamed_from for l in proposed.labels.values() if l.renamed_from}
    for role in roles:
        if status[role] != "ok":
            out["roles"][role] = {"status": "unknown", "note": status[role]}
            continue
        a, p = seen["approved"].get(role, {}), seen["proposed"][role]
        labels: dict[str, Any] = {}
        names = list(proposed.labels) + [n for n in a if n not in proposed.labels and n not in renamed.values()]
        for name in names:
            old = a.get(renamed.get(name, name)) if a else None
            new = p.get(name)
            olds, news = old or set(), new or set()
            labels[name] = {"approved": len(olds), "proposed": len(news), "gained": len(news - olds),
                            "lost": len(olds - news), "granted": [old is not None, new is not None]}
            if name not in proposed.labels:
                labels[name]["retired"] = True
        out["roles"][role] = {"status": "ok", "labels": labels}
    return out
