"""Who reads what, as a drawing: roles, which role is in which, and the labels each one reads.

At a past instant a role needs the access of then and of now, as the policies ask (``access_history``), so a
grant is drawn only when both allow it. Role membership is today's in both. A reader the spec names but whose SELECT
was taken away in the database has no line: the database would refuse it.

What a grant lets through is not worked out here: the page counts rows as the role itself.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from . import access_history, explore
from .spec import Label, Spec

MAX_ROLES = 30  # drawn at once
MAX_VALUES = 20  # values of a row rule listed for one role


def _pairs(conn: Any, names: list[str], how: str, others: list[str] | None = None) -> set[tuple[str, str]]:
    """(a, b): role a holds role b, by MEMBER or USAGE. A superuser holds every role, which says nothing here."""
    return {(a, b) for a, b in conn.execute(
        "SELECT a.rolname::text, b.rolname::text FROM pg_roles a, pg_roles b WHERE a.rolname = ANY(%s) AND a.oid <> b.oid "
        "AND NOT a.rolsuper AND (%s::text[] IS NULL OR b.rolname = ANY(%s)) AND pg_has_role(a.oid, b.oid, %s)",
        (names, others, others, how))}


def _rule(spec: Spec, l: Label) -> dict[str, Any] | None:
    """A label's row rule, with the column that decides: its own, or that of the parent a row_acl.from leads to."""
    if l.row_acl is None:
        return None
    # if_missing: who sees a row without a value, or without a parent when the rule follows an edge
    open_end = {"from_edge": l.row_acl.from_edge, "column": None, "role": None, "if_missing": l.row_acl.if_missing}
    at, seen = l, {l.name}
    while at.row_acl is not None and at.row_acl.from_edge:
        edge = spec.labels.get(at.row_acl.from_edge)
        up = spec.labels.get(edge.to_label) if edge and edge.to_label else None
        if up is None or up.name in seen:
            return open_end
        seen.add(up.name)
        at = up
    if at.row_acl is None:  # the parent has no rule of its own
        return open_end
    return open_end | {"column": at.row_acl.column, "role": at.row_acl.role}


def _values(template: str | None, member_of: set[str]) -> list[str]:
    """The values of the rule's column whose rows a role with these memberships may see."""
    if not template or "{value}" not in template:
        return []
    first, *more = (re.escape(p) for p in template.split("{value}"))
    pattern = re.compile(f"{first}(.*)" + "\\1".join(more), re.S)  # as format() fills it: the same value everywhere
    return sorted(m.group(1) for r in member_of if (m := pattern.fullmatch(r)))[:MAX_VALUES]


def _blocked(b: Any, graph: str, names: list[str], at: datetime | None) -> dict[str, set[str] | None]:
    """Labels each role could not read at the instant; None for a role this login may not ask about.

    current_user is the person in a team (teams.Team), whose shared login could ask about everyone."""
    none: dict[str, set[str] | None] = {n: set() for n in names}
    if at is None:
        return none
    conn = b.conn
    if not explore.is_table_store(b):
        then = b._readers_then(b._marker(graph), at, None) if b.name == "neo4j" else None
        return {n: {l for l, readers in (then or {}).items() if not access_history.could_read(conn, n, readers)} for n in names}
    if not conn.execute("SELECT to_regprocedure('governed_ontology.blocked_then(text, name)') IS NOT NULL").fetchone()[0]:
        return none
    out: dict[str, set[str] | None] = {}
    with b._reading(None, at.isoformat(), None):
        for n, may in conn.execute("SELECT rolname::text, (pg_has_role(session_user, oid, 'USAGE') OR pg_has_role(session_user, "
                                   "oid, 'SET')) AND (pg_has_role(current_user, oid, 'USAGE') OR pg_has_role(current_user, "
                                   "oid, 'SET')) FROM pg_roles WHERE rolname = ANY(%s)", (names,)).fetchall():
            out[n] = {l for l, in conn.execute("SELECT relname::text FROM pg_class WHERE oid = "
                                               "ANY(governed_ontology.blocked_then(%s, %s::name))", (graph, n))} if may else None
    return out


def build(b: Any, spec: Spec, offered: list[str], viewer: str | None, at: datetime | None = None) -> dict[str, Any]:
    """Roles, memberships and grants to draw.

    offered: roles the page can view as. viewer: the role looking, None for a login that no rule applies to.
    A login that may not read the approved spec gets the labels it reads and its own roles, from PostgreSQL's grants.
    """
    conn, labels = b.conn, list(spec.labels.values())
    readers = {r for l in labels for r in l.readers}
    known = bool(readers)
    existing = {r for r, in conn.execute("SELECT rolname::text FROM pg_roles WHERE rolname = ANY(%s) AND NOT rolsuper",
                                         ([*readers, *offered, *([viewer] if viewer else [])],))}
    names = [n for n in dict.fromkeys([*([viewer] if viewer else []), *sorted(readers), *offered]) if n in existing]
    holds = _pairs(conn, names, "USAGE", names)
    blocked = _blocked(b, spec.graph, names, at)

    tables = explore.is_table_store(b)
    granted = set(conn.execute(
        "SELECT r.rolname::text, c.relname::text FROM pg_roles r, pg_class c JOIN pg_namespace s ON s.oid = c.relnamespace "
        "WHERE r.rolname = ANY(%s) AND s.nspname = %s AND c.relname = ANY(%s) AND has_table_privilege(r.oid, c.oid, 'SELECT')",
        (names, spec.graph, [l.name for l in labels])).fetchall()) if tables else set()

    def today(n: str, l: Label) -> bool:
        named = n in l.readers or any((n, r) in holds for r in l.readers)
        return (named or not known) and ((n, l.name) in granted if tables else known)

    reads = {(n, l.name) for n in names if blocked.get(n) is not None for l in labels
             if today(n, l) and l.name not in blocked[n]}
    # leave out roles that read nothing here, unless they are what the reader of the page asked about
    drawn = [n for n in names if n == viewer or n in readers or any(r == n for r, _ in reads)]
    kept = drawn[:MAX_ROLES]
    member = _pairs(conn, kept, "MEMBER")
    rules = {l.name: _rule(spec, l) for l in labels}
    inside = {n: [p for p in kept if (n, p) in holds] for n in kept}
    roles = []
    for n in kept:
        roles.append({
            "role": n, "can_view_as": n in offered or n == viewer, "reader": n in readers,
            "unknown_then": blocked.get(n) is None,  # this login may not ask what the role could read at the instant
            # only the nearest: sales_lead is in sales through sales_desk when both are drawn
            "in": [p for p in inside[n] if not any(p in inside[q] for q in inside[n])],
            "values": {name: _values(r["role"], {n} | {b_ for a, b_ in member if a == n}) for name, r in rules.items() if r}})
    grants = [{"role": n, "label": l.name} for n in kept for l in labels if (n, l.name) in reads
              and (n in l.readers or not any((p, l.name) in reads for p in inside[n]))]
    return {"graph": spec.graph, "role": viewer, "as_of": at.isoformat() if at else "now", "spec_known": known, "roles": roles,
            "labels": [{"label": l.name, "kind": "edge" if l.is_edge else "vertex", "from": l.from_label, "to": l.to_label,
                        "rule": rules[l.name]} for l in labels],
            "grants": grants, "left_out": len(drawn) - len(kept)}
