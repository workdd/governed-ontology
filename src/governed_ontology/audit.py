"""Probe a graph as each role and compare what it sees with what it should see.

The expected set is computed here in Python from the approved spec and the raw
rows, independently of the generated SQL policies and of the grants in the
database, so a wrong policy or a stray grant cannot hide its own mistake:

* a role should read a label only if the spec lists it, or a role it belongs
  to, among the label's readers;
* a row-ACL label decides each row from the source column the spec names, and
  a row without a value follows the spec's ``if_missing``, not the stored ``_acl``.
  When the spec does not keep that column as a property, the row cannot be
  checked independently: it is reported as unverifiable and left out of the
  comparison, never judged by its own ``_acl``.
* a past instant needs access then and now: a role sees a past row only if the
  label's readers of that time and today's both include it, and the row ACL
  allows both the version of that time and the row's latest version;
* a ``row_acl.from`` label decides each row from its parent: the vertex at the
  end of its ``from`` edge valid at that time, judged by the parent's column as
  above. A row without such an edge follows its own ``if_missing``.

``grant_drift`` separately compares the database's grants with the spec.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

import psycopg

from . import access_history, db
from .dialect import Dialect, detect
from .policy import qi
from .spec import Spec

PROBES = {
    "label": None,  # one query per label, filled in at run time
    "any_vertex": "MATCH (n) RETURN id(n)",
    "any_edge": "MATCH ()-[e]->() RETURN id(e)",
    "var_length": "MATCH ()-[*1..3]->(m) RETURN id(m)",
}


def probes(d: Dialect, graph: str, spec: Spec) -> dict[str, str]:
    """The probe queries in the store's own language: Cypher on AGE, SQL on plain PostgreSQL."""
    if d.name == "age":
        out = {f"label:{l.name}": f"MATCH (n:{l.name}) RETURN id(n)" for l in spec.vertices()}
        return out | {k: v for k, v in PROBES.items() if v}
    g = qi(graph)
    out = {f"label:{l.name}": f"SELECT id FROM {g}.{qi(l.name)}" for l in spec.vertices()}
    out["any_vertex"] = f"SELECT id FROM {g}.{qi(d.vparent)}"
    out["any_edge"] = f"SELECT id FROM {g}.{qi(d.eparent)}"
    # the ends of every 1..3 hop walk along visible edges, as MATCH ()-[*1..3]->(m) on AGE
    out["var_length"] = (
        f"WITH RECURSIVE w(id, depth) AS (SELECT end_id, 1 FROM {g}.{qi(d.eparent)} "
        f"UNION ALL SELECT e.end_id, w.depth + 1 FROM w JOIN {g}.{qi(d.eparent)} e ON e.start_id = w.id "
        f"WHERE w.depth < 3) SELECT DISTINCT id FROM w")
    return out


def _probe(conn: psycopg.Connection, d: Dialect, graph: str, query: str) -> list[tuple]:
    if d.name == "age":
        return db.cypher(conn, graph, query, ["id"])
    return conn.execute(query).fetchall()


@dataclass
class ProbeResult:
    role: str
    probe: str
    leaked: set[int] = field(default_factory=set)
    missing: set[int] = field(default_factory=set)
    denied: bool = False
    note: str = ""
    unverifiable: int = 0
    skipped: bool = False
    exposed: bool = False  # a probe without row ids (graph stats) answered when it should be denied

    @property
    def ok(self) -> bool:
        return not self.leaked and not self.exposed

    def __str__(self) -> str:
        if self.skipped:
            return f"{self.role:16} {self.probe:20} skipped ({self.note})"
        if self.denied:
            return f"{self.role:16} {self.probe:20} denied ({self.note})"
        if self.exposed:
            return f"{self.role:16} {self.probe:20} LEAK ({self.note})"
        state = "LEAK" if self.leaked else ("over-blocked" if self.missing else "ok")
        extra = f" leaked={sorted(self.leaked)[:5]}" if self.leaked else ""
        extra += f" missing={len(self.missing)}" if self.missing else ""
        extra += f" unverifiable={self.unverifiable}" if self.unverifiable else ""
        return f"{self.role:16} {self.probe:20} {state}{extra}"


def _ts(v) -> datetime | None:
    return None if v is None else datetime.fromisoformat(v)


def _valid(props: dict, at: datetime) -> bool:
    f, t = _ts(props.get("_valid_from")), _ts(props.get("_valid_to"))
    return (f is None or f <= at) and (t is None or at < t)


def _ends(props: dict) -> tuple:
    """Order of a row's versions: the open one last, then by when they ended and began."""
    end, start = _ts(props.get("_valid_to")), _ts(props.get("_valid_from"))
    return (end is None, end.timestamp() if end else 0.0, start.timestamp() if start else 0.0)


def expected(conn: psycopg.Connection, spec: Spec, role: str, at: datetime,
             unverifiable: set[int] | None = None,
             then: dict[str, list[str]] | None = None) -> tuple[dict[str, set[int]], set[int]]:
    """Vertex ids per label and edge ids the role should see at the given time.

    then: the readers each label had at that time (access_history.readers_at), None for a current read.

    Ids of rows whose row ACL cannot be recomputed from the spec are added to ``unverifiable``.
    """
    g = spec.graph

    def vertex_rows(label: str):
        for gid, props in conn.execute(f"SELECT id, properties::text FROM {qi(g)}.{qi(label)}"):
            yield int(str(gid)), db.loads(props)

    def edge_rows(label: str):
        for gid, s, e, props in conn.execute(
                f"SELECT id, start_id, end_id, properties::text FROM {qi(g)}.{qi(label)}"):
            yield int(str(gid)), int(str(s)), int(str(e)), db.loads(props)

    return expected_from(spec, at, membership(conn, role), vertex_rows, edge_rows, unverifiable,
                         then=then)


def membership(conn: psycopg.Connection, role: str):
    """is_member(r): whether role belongs to r in PostgreSQL, cached per name."""
    member: dict[str, bool] = {}

    def is_member(acl: str) -> bool:
        if acl == role:
            return True
        if acl not in member:
            row = conn.execute(
                "SELECT pg_has_role(%s, r.oid, 'MEMBER') FROM pg_roles r WHERE r.rolname = %s", (role, acl)
            ).fetchone()
            member[acl] = bool(row and row[0])
        return member[acl]
    return is_member


def expected_from(spec: Spec, at: datetime, is_member, vertex_rows, edge_rows,
                  unverifiable: set | None = None, then: dict[str, list[str]] | None = None,
                  every_vertex=None, every_edge=None) -> tuple[dict[str, set], set]:
    """What a role should see, from the spec and the raw rows alone, whatever store holds them.

    A past row needs access then and now: then holds the readers each label had at that time (None:
    today's), and each row is judged by its version of that time and by its latest version.
    every_vertex and every_edge yield all versions, when vertex_rows and edge_rows hold only those of at.

    is_member(role) says whether the probed role belongs to role (itself included); vertex_rows(label)
    yields (id, properties) and edge_rows(label) yields (id, start id, end id, properties).
    """
    unknown = unverifiable if unverifiable is not None else set()

    def can_read(label: str) -> bool:
        return any(is_member(r) for r in spec.labels[label].readers) and (
            then is None or label not in then or any(is_member(r) for r in then[label]))

    parent_of: dict = {}  # child vertex id -> props of its parent version valid at `at`
    for label in spec.vertices():
        if label.row_acl and label.row_acl.from_edge:
            edge = spec.labels[label.row_acl.from_edge]
            parents = {gid: p for gid, p in vertex_rows(edge.to_label) if _valid(p, at)}
            for _, s, e, p in edge_rows(edge.name):
                if _valid(p, at) and e in parents:
                    parent_of[s] = parents[e]

    def row_visible(label, p: dict, gid) -> bool:
        acl = label.row_acl
        if acl is None:
            return True
        if acl.from_edge:
            if gid not in parent_of:
                return acl.if_missing == "readers"
            parent = spec.labels[spec.labels[acl.from_edge].to_label]
            return row_visible(parent, parent_of[gid], gid)
        if acl.column not in p and acl.column in label.properties:
            want = None  # the column is kept as a property and is NULL for this row
        elif acl.column not in p:
            unknown.add(gid)  # not kept as a property: nothing independent to check against
            return False
        else:
            want = acl.role_for(p[acl.column])
        if not want:
            return acl.if_missing == "readers"
        return is_member(want)

    # the latest version of every row, and of a row_acl.from label the parent that version hangs from
    latest: dict[str, dict[str, tuple]] = {}
    for label in spec.labels.values():
        if label.row_acl:
            rows = ((i, None, None, p) for i, p in (every_vertex or vertex_rows)(label.name)) if not label.is_edge \
                else (every_edge or edge_rows)(label.name)
            by_key = latest[label.name] = {}
            for gid, _, _, p in rows:
                key = p.get("_key")
                if key not in by_key or _ends(p) > _ends(by_key[key][1]):
                    by_key[key] = (gid, p)
            if label.row_acl.from_edge:
                edge = spec.labels[label.row_acl.from_edge]
                versions = dict((every_vertex or vertex_rows)(edge.to_label))
                last = {gid: p for gid, p in by_key.values()}
                for _, s, e, p in (every_edge or edge_rows)(edge.name):
                    # valid until the child's latest version ended, so its parent when it was last current
                    if s in last and e in versions and p.get("_valid_to") == last[s].get("_valid_to"):
                        parent_of[("latest", s)] = versions[e]

    def allowed(label, p: dict, gid) -> bool:
        if not row_visible(label, p, gid):
            return False
        now = latest.get(label.name, {}).get(p.get("_key"))
        if now is not None and "_acl_now" in now[1]:
            return is_member(now[1]["_acl_now"])  # the latest version was pruned: its value is all that is left of it
        if now is None or now[0] == gid:
            return True
        return row_visible(label, now[1], ("latest", now[0]) if label.row_acl.from_edge else gid)

    vertices: dict[str, set] = {}
    for label in spec.vertices():
        ids: set = set()
        if can_read(label.name):
            for gid, p in vertex_rows(label.name):
                if _valid(p, at) and allowed(label, p, gid):
                    ids.add(gid)
        vertices[label.name] = ids
    visible_v = set().union(*vertices.values()) if vertices else set()
    edges: set = set()
    for label in spec.edges():
        if not can_read(label.name):
            continue
        for gid, s, e, p in edge_rows(label.name):
            if _valid(p, at) and allowed(label, p, gid) and s in visible_v and e in visible_v:
                edges.add(gid)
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


def run(conn: psycopg.Connection, spec: Spec, roles: list[str], as_of: datetime | None = None,
        dialect: Dialect | None = None, history: bool = True) -> list[ProbeResult]:
    """history False: do not read who could read each label at as_of, for roles that read nothing today."""
    d = dialect or detect(conn, spec.graph, spec.store)
    # the database's clock, the one readers' queries filter on, not the client's
    at = as_of or conn.execute("SELECT clock_timestamp()").fetchone()[0]
    then = access_history.readers_at(conn, spec.graph, as_of) if as_of and history else None
    results: list[ProbeResult] = []
    for role in roles:
        # a failed role switch must not read as "denied": then nothing was checked
        try:
            with conn.transaction(), db.as_role(conn, role):
                pass
        except psycopg.Error as e:
            results.append(ProbeResult(role, "all", skipped=True,
                                       note=f"cannot act as this role: {e.diag.message_primary}"))
            continue
        unknown: set[int] = set()
        vertices, edges = expected(conn, spec, role, at, unknown, then)
        all_v = set().union(*vertices.values()) if vertices else set()
        queries = probes(d, spec.graph, spec)
        wanted: dict[str, tuple[str, set[int]]] = {
            f"label:{name}": (queries[f"label:{name}"], ids) for name, ids in vertices.items()
        }
        wanted["any_vertex"] = (queries["any_vertex"], all_v)
        wanted["any_edge"] = (queries["any_edge"], edges)
        wanted["var_length"] = (queries["var_length"], _reachable(conn, spec, all_v, edges))
        for probe, (query, want) in wanted.items():
            res = ProbeResult(role, probe)
            try:
                with conn.transaction(), db.as_role(conn, role, at.isoformat()):
                    got = {int(str(r[0])) for r in _probe(conn, d, spec.graph, query)}
            except psycopg.errors.InsufficientPrivilege as e:
                res.denied, res.note = True, e.diag.message_primary
                results.append(res)
                continue
            if probe == "var_length" and d.name == "age" and role in spec.vle_roles:
                res.note = "trusted for variable-length paths, not checked"
                results.append(res)
                continue
            res.unverifiable = len(got & unknown)
            res.leaked = got - want - unknown
            res.missing = want - got
            results.append(res)
        if d.name == "age":  # the postgres store has no graph cache that skips row security
            results.append(_stats_probe(conn, spec, role))
    return results


def _stats_probe(conn: psycopg.Connection, spec: Spec, role: str) -> ProbeResult:
    """Graph stats read AGE's cache, which ignores RLS: only vle_roles may call them."""
    res = ProbeResult(role, "graph_stats")
    try:
        with conn.transaction(), db.as_role(conn, role):
            conn.execute("SELECT ag_catalog.age_graph_stats(%s::ag_catalog.agtype)", (db.dumps(spec.graph),))
    except psycopg.errors.InsufficientPrivilege as e:
        res.denied, res.note = True, e.diag.message_primary
        return res
    if role in spec.vle_roles:
        res.note = "trusted for graph stats, not checked"
    else:
        res.exposed, res.note = True, "age_graph_stats answered for a role not in vle_roles"
    return res


NO_GRANT = "(no grant)"


def run_without_grants(conn: psycopg.Connection, spec: Spec, as_of: datetime | None = None,
                       dialect: Dialect | None = None) -> list[ProbeResult]:
    """Probe as a throwaway role that holds no grant of its own, only what PUBLIC has.

    It must see nothing: this checks that the installed policy denies by default, even
    when the spec lists no restricted reader. The role is created and dropped inside one
    transaction that is rolled back, so nothing is left behind.
    """
    name = f"governed_ontology_audit_{uuid.uuid4().hex[:8]}"
    try:
        with conn.transaction(force_rollback=True):
            conn.execute(f"CREATE ROLE {qi(name)} NOLOGIN")
            # PostgreSQL 16 gives a non-superuser creator ADMIN but not SET on the new role
            conn.execute(f"GRANT {qi(name)} TO SESSION_USER WITH SET TRUE")
            results = run(conn, spec, [name], as_of, dialect, history=False)
    except psycopg.errors.InsufficientPrivilege as e:
        return [ProbeResult(NO_GRANT, "all", skipped=True,
                            note=f"cannot create a probe role: {e.diag.message_primary}")]
    for r in results:
        r.role = NO_GRANT
    return results


def grant_drift(conn: psycopg.Connection, spec: Spec, dialect: Dialect | None = None) -> list[str]:
    """Differences between the database's grants and what the spec allows."""
    g = spec.graph
    d = dialect or detect(conn, g, spec.store)
    out: list[str] = []
    tables = conn.execute(
        """SELECT c.relname, coalesce(array_agg(DISTINCT r.rolname) FILTER (WHERE r.rolname IS NOT NULL), '{}')
           FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           LEFT JOIN LATERAL aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a
                  ON a.privilege_type = 'SELECT' AND a.grantee <> c.relowner
           LEFT JOIN pg_roles r ON r.oid = a.grantee
           WHERE n.nspname = %s AND c.relkind IN ('r', 'p')
             AND c.relname IN (SELECT x.name FROM (""" + d.labels_sql(g) + """) x)
           GROUP BY c.relname""",
        (g,),
    ).fetchall()
    for name, grantees in tables:
        allowed = set(spec.labels[name].readers) if name in spec.labels else set()
        extra = sorted(set(grantees) - allowed)
        if extra:
            what = "retired label" if name not in spec.labels else "label"
            out.append(f"{what} {name}: SELECT granted to {extra}, not readers in the spec")
        if conn.execute(
            "SELECT has_table_privilege('public', %s, 'SELECT')", (f"{qi(g)}.{qi(name)}",)
        ).fetchone()[0]:
            out.append(f"label {name}: SELECT granted to PUBLIC")
    if d.name != "age":
        return out
    vle = conn.execute(
        """SELECT DISTINCT coalesce(r.rolname, 'PUBLIC') FROM pg_proc p
           JOIN pg_namespace n ON n.oid = p.pronamespace,
           aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
           LEFT JOIN pg_roles r ON r.oid = a.grantee
           WHERE n.nspname = 'ag_catalog' AND p.proname IN ('age_vle', 'age_vertex_stats', 'age_graph_stats')
             AND a.privilege_type = 'EXECUTE' AND a.grantee <> p.proowner"""
    ).fetchall()
    trusted = {r for (r,) in conn.execute("SELECT role FROM governed_ontology.vle_grant")} if conn.execute(
        "SELECT to_regclass('governed_ontology.vle_grant')").fetchone()[0] else set(spec.vle_roles)
    extra = sorted({r for (r,) in vle} - trusted)
    if extra:
        out.append(f"variable-length path functions: EXECUTE held by {extra}, not in any graph's vle_roles")
    return out
