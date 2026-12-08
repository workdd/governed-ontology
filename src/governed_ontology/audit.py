"""Probe a graph as each role and compare what it sees with what it should see.

The expected set is computed here in Python from the raw tables, independently
of the generated SQL policies, so a wrong policy cannot hide its own mistake.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

import psycopg

from . import db
from .policy import qi
from .spec import Spec

PROBES = {
    "label": None,  # one query per label, filled in at run time
    "any_vertex": "MATCH (n) RETURN id(n)",
    "any_edge": "MATCH ()-[e]->() RETURN id(e)",
    "var_length": "MATCH ()-[*1..3]->(m) RETURN id(m)",
}


@dataclass
class ProbeResult:
    role: str
    probe: str
    leaked: set[int] = field(default_factory=set)
    missing: set[int] = field(default_factory=set)
    denied: bool = False
    note: str = ""

    @property
    def ok(self) -> bool:
        return not self.leaked

    def __str__(self) -> str:
        if self.denied:
            return f"{self.role:16} {self.probe:20} denied ({self.note})"
        state = "LEAK" if self.leaked else ("over-blocked" if self.missing else "ok")
        extra = f" leaked={sorted(self.leaked)[:5]}" if self.leaked else ""
        extra += f" missing={len(self.missing)}" if self.missing else ""
        return f"{self.role:16} {self.probe:20} {state}{extra}"


def _ts(v) -> datetime | None:
    return None if v is None else datetime.fromisoformat(v)


def _valid(props: dict, at: datetime) -> bool:
    f, t = _ts(props.get("_valid_from")), _ts(props.get("_valid_to"))
    return (f is None or f <= at) and (t is None or at < t)


def expected(conn: psycopg.Connection, spec: Spec, role: str, at: datetime) -> tuple[dict[str, set[int]], set[int]]:
    """Vertex ids per label and edge ids the role should see at the given time."""
    g = spec.graph
    member: dict[str, bool] = {}

    def is_member(acl: str) -> bool:
        if acl not in member:
            row = conn.execute(
                "SELECT pg_has_role(%s, r.oid, 'MEMBER') FROM pg_roles r WHERE r.rolname = %s", (role, acl)
            ).fetchone()
            member[acl] = bool(row and row[0])
        return member[acl]

    def can_read(label: str) -> bool:
        return conn.execute("SELECT has_table_privilege(%s, %s, 'SELECT')", (role, f"{qi(g)}.{qi(label)}")).fetchone()[0]

    vertices: dict[str, set[int]] = {}
    for label in spec.vertices():
        ids: set[int] = set()
        if can_read(label.name):
            for gid, props in conn.execute(f"SELECT id, properties::text FROM {qi(g)}.{qi(label.name)}"):
                p = db.loads(props)
                if _valid(p, at) and ("_acl" not in p or is_member(p["_acl"])):
                    ids.add(int(str(gid)))
        vertices[label.name] = ids
    visible_v = set().union(*vertices.values()) if vertices else set()
    edges: set[int] = set()
    for label in spec.edges():
        if not can_read(label.name):
            continue
        for gid, s, e, props in conn.execute(
            f"SELECT id, start_id, end_id, properties::text FROM {qi(g)}.{qi(label.name)}"
        ):
            p = db.loads(props)
            if (_valid(p, at) and ("_acl" not in p or is_member(p["_acl"]))
                    and int(str(s)) in visible_v and int(str(e)) in visible_v):
                edges.add(int(str(gid)))
    return vertices, edges


def _reachable(conn: psycopg.Connection, spec: Spec, vertices: set[int], edges: set[int]) -> set[int]:
    """Vertices at the end of a 1..3 hop path over visible edges, for the var_length probe."""
    adj: dict[int, set[int]] = {}
    for label in spec.edges():
        for gid, s, e in conn.execute(f"SELECT id, start_id, end_id FROM {qi(spec.graph)}.{qi(label.name)}"):
            if int(str(gid)) in edges:
                adj.setdefault(int(str(s)), set()).add(int(str(e)))
    out: set[int] = set()
    frontier = set(vertices)
    for _ in range(3):
        frontier = {n for v in frontier for n in adj.get(v, ())}
        out |= frontier
    return out & vertices


def run(conn: psycopg.Connection, spec: Spec, roles: list[str], as_of: datetime | None = None) -> list[ProbeResult]:
    at = as_of or datetime.now(timezone.utc)
    results: list[ProbeResult] = []
    for role in roles:
        vertices, edges = expected(conn, spec, role, at)
        all_v = set().union(*vertices.values()) if vertices else set()
        wanted: dict[str, tuple[str, set[int]]] = {
            f"label:{name}": (f"MATCH (n:{name}) RETURN id(n)", ids) for name, ids in vertices.items()
        }
        wanted["any_vertex"] = (PROBES["any_vertex"], all_v)
        wanted["any_edge"] = (PROBES["any_edge"], edges)
        wanted["var_length"] = (PROBES["var_length"], _reachable(conn, spec, all_v, edges))
        for probe, (query, want) in wanted.items():
            res = ProbeResult(role, probe)
            try:
                with conn.transaction(), db.as_role(conn, role, at.isoformat()):
                    got = {int(str(r[0])) for r in db.cypher(conn, spec.graph, query, ["id"])}
            except psycopg.errors.InsufficientPrivilege as e:
                res.denied, res.note = True, e.diag.message_primary
                results.append(res)
                continue
            if probe == "var_length" and role in spec.vle_roles:
                res.note = "trusted for variable-length paths, not checked"
                results.append(res)
                continue
            res.leaked = got - want
            res.missing = want - got
            results.append(res)
    return results
