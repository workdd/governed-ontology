"""A local, read-only dashboard for a governed graph.

``governed-ontology dashboard --graph G`` serves one app on 127.0.0.1 (the files in ``web/``). Every
number on it comes from the database as a role sees it:

* the login role by default;
* another role when the viewer picks one, through ``SET LOCAL ROLE``, which
  PostgreSQL allows only when the login is a member of that role.

Scenarios run one query several times side by side, each run under its own
role, ``as_of`` and ``known_at``, and show the settings each run used. Without a
scenarios file they are derived from the applied spec and the load log.

Nothing on the page writes. The server answers only requests addressed to the
loopback host and JSON requests carrying its own header, so another site open in
the same browser cannot read or drive it.
"""

from __future__ import annotations

import json
import re
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from . import access_map, backend, db, explore, governance, instants, runs
from .mcp_server import ToolError, Tools, _json
from .policy import qi
from .spec import Spec, SpecError
from .spec import diff as spec_diff

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HEADER = "X-Governed-Ontology"


class DashboardError(ValueError):
    pass


def _ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        t = datetime.fromisoformat(value)
    except ValueError as e:
        raise DashboardError("as_of must be an ISO 8601 date or timestamp") from e
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def _at(value: datetime | str) -> datetime:
    return datetime.fromisoformat(value) if isinstance(value, str) else value


def _role(value: str | None) -> str | None:
    if value and not _IDENT.match(value):
        raise DashboardError("role must be a plain identifier")
    return value or None


def as_role(dsn: str, role: str) -> str:
    """dsn whose connections start as role, so that RESET ROLE stays there too."""
    had = conninfo_to_dict(dsn).get("options")
    return make_conninfo(dsn, options=" ".join(x for x in (had, f"-c role={role}") if x))


MAX_RUNS = 6
MAX_DRAW = 40  # vertices per label drawn in a scenario column
MAX_CHANGES = 200  # changes listed between two instants; all are counted
STATIC_COMPARED = 16  # newest instants a static copy can compare with each other
MAX_LABELS = 6  # vertex labels drawn when an instant is opened, unless the page names them
STATIC_INSTANTS = 16  # loads and approvals a static copy can open, besides every tag
MAX_EDGES = explore.MAX_EDGES
MAX_CANDIDATES = 12  # roles whose rows are counted to pick the one an all-seeing login starts as
ACTIVITY_LOADS = 24  # newest loads whose changes the timeline draws as bars
ACTIVITY_SECONDS = 4.0
LOAD_CHANGES_SECONDS = 8.0  # the same per label and with the links, for the Loads screen


def load_scenarios(path: str) -> list[dict[str, Any]]:
    """Read a scenarios file: a JSON list of {title, description?, cypher or sql, columns, runs}.

    Each run is {label, role?, as_of?, known_at?}.
    """
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, list):
        raise DashboardError("a scenarios file holds a JSON list")
    out = []
    for i, sc in enumerate(raw):
        if not isinstance(sc, dict) or not sc.get("title") or not (sc.get("cypher") or sc.get("sql")) \
                or not sc.get("runs"):
            raise DashboardError(f"scenario {i}: needs title, cypher (or sql, for the postgres store) and runs")
        cols = sc.get("columns") or ["result"]
        labels = sc.get("labels") or []
        if not isinstance(labels, list) or not all(isinstance(l, str) and _IDENT.match(l) for l in labels):
            raise DashboardError(f"scenario {i}: labels is a list of label names")
        out.append({"title": str(sc["title"]), "description": str(sc.get("description", "")), "labels": labels,
                    "cypher": str(sc.get("cypher") or sc["sql"]),
                    "columns": cols if isinstance(cols, list) else str(cols).split(","),
                    "runs": [_run(r) for r in sc["runs"]][:MAX_RUNS]})
    return out


def _run(r: Any) -> dict[str, Any]:
    if not isinstance(r, dict):
        raise DashboardError("each run is an object with label, role, as_of, known_at")
    run = {"label": str(r.get("label") or r.get("role") or "login"), "role": _role(r.get("role")),
           "as_of": r.get("as_of") or None, "known_at": r.get("known_at") or None}
    for k in ("as_of", "known_at"):
        if run[k]:
            _ts(run[k])
    return run


def settings(run: dict[str, Any]) -> list[str]:
    """The statements a run executes before its query, as the page shows them."""
    out = ["SET TRANSACTION READ ONLY;"]
    if run.get("role"):
        out.append(f"SET LOCAL ROLE {qi(run['role'])};")  # as Tools.query runs it
    for k in ("as_of", "known_at"):
        if run.get(k):
            out.append(f"SET LOCAL governed_ontology.{k} = '{run[k]}';")
    return out


def _iso(t: datetime | None) -> str | None:
    return t.isoformat() if t else None


CYPHER_COUNT = "MATCH (n) RETURN labels(n), count(*)"
SQL_COUNT = ("SELECT c.relname AS label, count(*) AS n FROM _vertex v\n"
             "JOIN pg_class c ON c.oid = v.tableoid GROUP BY 1 ORDER BY 1")


class Data:
    """What the page shows. Each method opens its own short connection.

    With person, a shared login serves that role alone (teams.Team): every connection starts as it, a role to view as
    must be one it may switch to itself, and a query it wrote runs where the role cannot change.
    """

    def __init__(self, dsn: str, graph: str, scenarios: list[dict[str, Any]] | None = None, max_age: str | None = None,
                 person: str | None = None):
        self.dsn, self.graph, self.max_age, self.person = dsn, graph, max_age, person
        if person is not None:
            self.dsn = as_role(dsn, person)
        self.tools = Tools(self.dsn, graph, role_of=(lambda: person) if person is not None else None)
        self._scenarios = scenarios
        self.tools.check = self._check

    def _check(self, conn: psycopg.Connection) -> None:
        """Ask nothing on a connection that is not the person's: a proxy may drop the option that names the role,
        and a role may have gained rights since the person signed in."""
        if self.person is None:
            return
        me, above = conn.execute("SELECT rolname, rolsuper OR rolbypassrls FROM pg_roles "
                                 "WHERE rolname = current_user").fetchone()
        if me != self.person or above:
            raise DashboardError(f"the database did not let this server act as {self.person} alone")

    @contextmanager
    def _open(self):
        with db.connect(self.dsn) as conn:
            self._check(conn)
            yield conn

    def _as(self, value: str | None) -> str | None:
        """The role to view as. For a person of a team, only one the person could switch to: the login could to all."""
        role = _role(value)
        if role is not None and not self._may_view(role):
            raise DashboardError(f"{self.person} may not view as {role}")
        return role

    def _may_view(self, role: str) -> bool:
        if self.person is None or role == self.person:
            return True
        with self._open() as conn:
            how = "SET" if conn.info.server_version >= 160000 else "MEMBER"
            return conn.execute("SELECT EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname = %s AND NOT r.rolsuper "
                                "AND NOT r.rolbypassrls AND pg_has_role(current_user, r.oid, %s))", (role, how)).fetchone()[0]

    def _run(self, r: Any) -> dict[str, Any]:
        run = _run(r)
        self._as(run["role"])
        return run

    def _spec(self, conn) -> Spec | None:
        try:
            return governance.readable_spec(conn, self.graph)
        except (governance.GovernanceError, psycopg.Error, SpecError):
            return None

    def _count(self, conn, label: str, edge: bool, role: str | None, at: datetime | None) -> int | None:
        """Rows of a label visible to the role at the time; None when the role may not read it."""
        b = backend.for_connection(conn, self.graph)
        try:
            if explore.is_table_store(b) and self._sees_every_version(conn, b, role):
                with explore.reading(b, Spec(graph=self.graph, version=0, schema=""), role, _iso(at)) as r:
                    return r.count(label)
            return b.count(label, edge, graph=self.graph, role=role or None, as_of=_iso(at))
        except backend.PermissionDenied:
            return None

    def _sees_every_version(self, conn, b, role: str | None) -> bool:
        """Whether row-level security leaves the role alone, so that a plain count takes in past versions."""
        with b._reading(role, None, None):
            return not conn.execute("SELECT row_security_active(%s)",
                                    (f"{qi(self.graph)}.{qi(b.dialect.vparent)}",)).fetchone()[0]

    def _loads_seen(self, conn, role: str | None) -> list[dict[str, Any]]:
        """The loads as the role may see them, oldest first: from the load log when it may read it, else only
        when each ran, from the timeline. What a load wrote counts rows the role may not see."""
        try:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                if role:
                    conn.execute(f"SET LOCAL ROLE {qi(role)}")
                rows = conn.execute("SELECT as_of, loaded_at, loaded_by, ontology_version, stats FROM governed_ontology.load_log "
                                    "WHERE graph = %s ORDER BY as_of", (self.graph,)).fetchall()
            return [dict(zip(("as_of", "loaded_at", "loaded_by", "ontology_version", "stats"), r)) for r in rows]
        except psycopg.errors.UndefinedTable:
            return []  # nothing was ever loaded into this database
        except psycopg.errors.InsufficientPrivilege:
            events = instants.timeline(conn, self.graph, limit=1000, role=role)["events"]
            return [{"as_of": e["as_of"], "loaded_at": e["loaded_at"], "loaded_by": None, "ontology_version": e["version"],
                     "stats": None} for e in reversed(events) if e["kind"] == "load"]

    def session(self) -> dict[str, Any]:
        """What the page needs once: who is signed in, the roles to view as, and what the store can do."""
        who, store = self.tools.whoami(), self.tools.store()
        with self._open() as conn:
            spec = self._spec(conn)
            bypass, = conn.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user").fetchone()
            b = backend.for_connection(conn, self.graph)
            if explore.is_table_store(b):
                bypass = self._sees_every_version(conn, b, None)  # a table owner is not filtered either
            # outside PostgreSQL only Enterprise editions can answer as another role, and keep past instants on Neo4j
            full = explore.is_table_store(b) or b.edition() == "enterprise"
            past = full and store != "memgraph"
            roles = explore.roles_to_view_as(conn, spec) if full else []
            start = None
            if bypass and roles and spec is not None:  # start as the role that sees most, not as a login no rule applies to
                readers = {r for l in spec.labels.values() for r in l.readers}
                acting = [r for r in roles if r not in spec.vle_roles and r not in spec.approvers][:MAX_CANDIDATES]
                seen = {r: sum(self._count(conn, l.name, False, r, None) or 0 for l in spec.vertices()) for r in acting}
                start = max(seen, key=lambda r: (seen[r], r in readers), default=None)
        return {"graph": self.graph, "login": who["user"], "roles": roles, "start_as": start, "bypasses_rls": bool(bypass),
                "store": store, "language": "sql" if store == "postgres" else "cypher", "has_past": past,
                "applied_version": spec.version if spec else None,
                "count_query": SQL_COUNT if store == "postgres" else CYPHER_COUNT}

    def overview(self, role: str | None = None, as_of: str | None = None) -> dict[str, Any]:
        role, at = self._as(role), _ts(as_of)
        who = self.tools.whoami()
        with self._open() as conn:
            spec = self._spec(conn)
            bypass, = conn.execute(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = %s", (role or who["user"],)).fetchone()
            last, last_error = None, None
            try:
                loads = self._loads_seen(conn, role)
                last = {k: v for k, v in loads[-1].items() if k != "stats"} if loads else None
            except instants.InstantError as e:
                last_error = str(e)
            except psycopg.Error as e:
                last_error = e.diag.message_primary or type(e).__name__
            acts_as = {r for r, in conn.execute("SELECT rolname FROM pg_roles WHERE pg_has_role(%s, oid, 'MEMBER')",
                                                (role or who["user"],))}
            labels = []
            for l in (spec.labels.values() if spec else []):
                labels.append({
                    "label": l.name, "kind": "edge" if l.is_edge else "vertex", "table": l.table,
                    "readers": l.readers, "row_acl": l.row_acl.describe() if l.row_acl else None,
                    "granted_through": sorted(acts_as & set(l.readers)),
                    "row_rule": {"column": l.row_acl.column, "role": l.row_acl.role, "from_edge": l.row_acl.from_edge}
                    if l.row_acl else None,
                    "description": l.meaning.description if l.meaning else None, "properties": list(l.properties),
                    "inferred": bool(getattr(l, "inferred", None)),
                    "from": l.from_label, "to": l.to_label,
                    "visible": self._count(conn, l.name, l.is_edge, role, at),
                })
        return _json({
            "graph": self.graph, "login": who["user"], "member_of": who["member_of"],
            "viewing_as": role or who["user"], "acts_as": sorted(r for r in acts_as if not r.startswith("pg_")),
            "bypasses_rls": bool(bypass), "as_of": at.isoformat() if at else "now",
            "applied_version": spec.version if spec else None,
            "approvers": spec.approvers if spec else [], "vle_roles": spec.vle_roles if spec else [],
            "last_load": last,
            "last_load_error": last_error,
            "labels": labels,
        })

    def roles(self) -> list[str]:
        """Roles named in the applied spec: readers, approvers, row ACL patterns are left out."""
        with self._open() as conn:
            spec = self._spec(conn)
        names = {r for l in (spec.labels.values() if spec else []) for r in l.readers}
        if not names:  # a plain reader gets no reader lists: offer the roles it can act as
            who = self.tools.whoami()
            names = {who["user"], *who["member_of"]}
        return sorted(names)

    def matrix(self, roles: list[str] | None = None, as_of: str | None = None,
               with_audit: bool = False) -> dict[str, Any]:
        at = _ts(as_of)
        roles = [_role(r) for r in (roles or self.roles())]
        mine = {r for r in roles if self._may_view(r)}
        with self._open() as conn:
            spec = self._spec(conn)
            if spec is None:
                raise DashboardError(f"{self.graph} has no applied version")
            rows = []
            for r in roles:
                try:
                    with conn.transaction():
                        conn.execute(f"SET LOCAL ROLE {qi(r)}")
                    switch = r in mine
                except psycopg.Error:
                    switch = False
                cells = {l.name: (self._count(conn, l.name, l.is_edge, r, at) if switch else "n/a")
                         for l in spec.labels.values()}
                rows.append({"role": r, "can_view_as": switch, "cells": cells})
            leaks: dict[str, Any] = {}
            unchecked: dict[str, dict[str, int]] = {}  # rows a probe returned and the audit could not judge
            audit_error = None
            if with_audit:
                try:
                    for res in backend.for_connection(conn, self.graph).audit(spec, [r for r in roles if r in mine], at):
                        cell = leaks.setdefault(res.role, {})
                        if res.unverifiable:
                            unchecked.setdefault(res.role, {})[res.probe] = res.unverifiable
                        cell[res.probe] = ("denied" if res.denied else
                                           f"leak {len(res.leaked)}" if res.leaked else
                                           f"over-blocked {len(res.missing)}" if res.missing else "ok")
                except psycopg.Error as e:
                    audit_error = ("audit needs a login that can read every label table "
                                   f"and switch to each role ({e.diag.message_primary})")
        return _json({"labels": [l.name for l in spec.labels.values()],
                      "kinds": {l.name: ("edge" if l.is_edge else "vertex") for l in spec.labels.values()},
                      "readers": {l.name: l.readers for l in spec.labels.values()},
                      "as_of": at.isoformat() if at else "now", "rows": rows,
                      "audit": leaks if with_audit else None, "unchecked": unchecked, "audit_error": audit_error})

    def access(self, role: str | None = None, as_of: str | None = None, offered: list[str] | None = None) -> dict[str, Any]:
        """Roles, memberships and grants to draw, at the instant: what allowed it then and allows it now.

        offered names the roles a page can view as, when it is a copy that offers only those.
        """
        role, at = self._as(role), _ts(as_of)
        with self._open() as conn:
            spec = self._spec(conn)
            if spec is None:
                raise DashboardError(f"{self.graph} has no applied version")
            b = backend.for_connection(conn, self.graph)
            viewer = role
            if role is None:  # the login itself, unless no rule applies to it
                viewer, free = conn.execute("SELECT rolname::text, rolsuper OR rolbypassrls FROM pg_roles "
                                            "WHERE rolname = current_user").fetchone()
                if free or (explore.is_table_store(b) and self._sees_every_version(conn, b, None)):
                    viewer = None
            if offered is None:
                full = explore.is_table_store(b) or b.edition() == "enterprise"
                offered = explore.roles_to_view_as(conn, spec) if full else []
            return _json(access_map.build(b, spec, offered, viewer, at))

    def versions(self) -> dict[str, Any]:
        return {"versions": self.tools.versions()}

    def diff(self, a: int, b: int) -> dict[str, Any]:
        with self._open() as conn:
            try:
                old, new = governance.get_spec(conn, self.graph, a), governance.get_spec(conn, self.graph, b)
            except governance.GovernanceError as e:
                raise DashboardError(str(e)) from e
        return {"changes": [{"kind": c.kind, "label": c.label, "detail": c.detail,
                             "widens_access": c.widens_access, "inferred": getattr(c, "inferred", False)}
                            for c in spec_diff(old, new)]}

    def history(self, role: str | None = None) -> dict[str, Any]:
        role = self._as(role)
        with self._open() as conn:
            spec = self._spec(conn)
            try:
                loads = self._loads_seen(conn, role)
            except instants.InstantError:
                loads = []  # a role that reads no label, or a store without a past
            except psycopg.Error as e:
                raise DashboardError(f"cannot read the loads: {e.diag.message_primary}") from e
            series: dict[str, list[int | None]] = {}
            for l in (spec.vertices() if spec else []):
                series[l.name] = [self._count(conn, l.name, False, role, _at(t["as_of"])) for t in loads]
        return _json({"loads": loads, "series": series,
                      "viewing_as": role})

    def loads(self, role: str | None = None, only: bool = False) -> dict[str, Any]:
        """Schedule, freshness and load runs of every graph in the database whose runs the role may see.

        Row-level security on governed_ontology.load_run decides that: its owner and each graph's approvers.
        With only, this dashboard's graph alone (a static copy must not name the others).
        """
        role = self._as(role)
        with self._open() as conn:
            try:
                with conn.transaction():
                    conn.execute("SET TRANSACTION READ ONLY")
                    if role:
                        conn.execute(f"SET LOCAL ROLE {qi(role)}")
                    reports = [runs.report(conn, g, max_age=self.max_age) for g in runs.graphs(conn)
                               if not only or g == self.graph]
            except psycopg.Error as e:
                raise DashboardError(f"cannot read the load runs: {e.diag.message_primary or e}") from e
        reports.sort(key=lambda r: r["graph"] != self.graph)  # this dashboard's graph first, then by name
        return _json({"graphs": reports, "viewing_as": role})

    def query(self, cypher: str, as_of: str | None, role: str | None, columns: list[str] | None,
              known_at: str | None = None, rows: int = 200) -> dict[str, Any]:
        """Run Cypher, or on the postgres store, which has none, SQL."""
        try:
            if self.tools.store() == "postgres":
                return self.tools.sql(cypher, as_of or None, rows, role=self._as(role), known_at=known_at or None)
            return self.tools.query(cypher, columns, as_of or None, rows, role=self._as(role), known_at=known_at or None)
        except ToolError as e:
            raise DashboardError(str(e)) from e

    def compare(self, cypher: str, columns: list[str] | None, runs: list[Any],
                labels: list[str] | None = None) -> dict[str, Any]:
        """The same query once per run; a run that is denied shows its error instead of rows.

        With labels, each run also gets the vertices of those labels and the edges between them
        that it can see, for the page to draw.
        """
        if not runs:
            raise DashboardError("give at least one run")
        spec = None
        if labels:
            with self._open() as conn:
                spec = self._spec(conn)
        out = []
        for run in [self._run(r) for r in runs][:MAX_RUNS]:
            res: dict[str, Any] = {**run, "settings": settings(run)}
            try:
                q = self.query(cypher, run["as_of"], run["role"], columns, run["known_at"], rows=50)
                res.update(rows=q["rows"], truncated=q.get("truncated", False))
            except DashboardError as e:
                res["error"] = str(e)
            if spec is not None:
                res["graph"] = self._graph(spec, labels, run)
            out.append(res)
        return {"runs": out}

    def timeline(self, role: str | None = None, limit: int = 100) -> dict[str, Any]:
        """Loads, approvals and tags as role may see them; each can be opened with graph()."""
        try:
            return self.tools.timeline(limit=limit, role=self._as(role)) | {"viewing_as": role}
        except ToolError as e:
            raise DashboardError(str(e)) from e

    def graph_at(self, role: str | None = None, as_of: str | None = None, labels: list[str] | None = None,
                 known_at: str | None = None) -> dict[str, Any]:
        """The graph of one instant as role sees it: the labels asked for, else those it reads."""
        spec, run = self._spec_now(), self._run({"label": "", "role": role, "as_of": as_of, "known_at": known_at})
        every = [l.name for l in spec.vertices()]
        g = self._graph(spec, labels or every, run, explore.MAX_NODES)
        if not labels:  # a label this role may not read has nothing to draw
            denied = {d["label"] for d in g["denied"]}
            g["labels"] = [l for l in g["labels"] if l not in denied]
        g["left_out"] = [n for n in every if n not in g["labels"] and n not in {d["label"] for d in g["denied"]}]
        with self._open() as conn:
            near = instants.thinned(conn, self.graph, run["as_of"], run["known_at"], role=run["role"])
        when = run["as_of"] or run["known_at"]
        return _json({"run": run, "graph": g, "warning": instants.warning(when, near) if near is not None else None})

    def _spec_now(self) -> Spec:
        with self._open() as conn:
            spec = self._spec(conn)
        if spec is None:
            raise DashboardError(f"{self.graph} has no applied version")
        return spec

    def node(self, label: str, key: str, role: str | None = None, as_of: str | None = None,
             known_at: str | None = None) -> dict[str, Any]:
        """One vertex as role sees it at the instant, and what happened to it at each load, in that role's view."""
        spec, run = self._spec_now(), self._run({"role": role, "as_of": as_of, "known_at": known_at})
        if label not in spec.labels or spec.labels[label].is_edge:
            raise DashboardError(f"no vertex label {label} that this role may read")
        with self._open() as conn:
            b = backend.for_connection(conn, self.graph)
            if not explore.is_table_store(b):
                found = self._vertex_cypher(spec, label, key, run)
                return _json({"run": run, "vertex": found, "history": None})
            with self._reader(b, spec, run) as r:
                if label not in r.readable:
                    raise DashboardError(f"permission denied for table {label}")
                row = r.vertex(label, key)
            line = self.timeline(run["role"], explore.HISTORY_LOADS)
            loads = sorted({e["as_of"] for e in line["events"] if e["kind"] == "load"}, key=_at)
            with self._reader(b, spec, {**run, "as_of": None, "known_at": None}) as r:
                past = explore.history(r, label, key, loads, line["more"])
        return _json({"run": run, "vertex": explore.drawn(spec.labels[label], row[1]) if row else None, "history": past})

    def neighbours(self, label: str, key: str, role: str | None = None, as_of: str | None = None,
                   known_at: str | None = None) -> dict[str, Any]:
        """The vertices one edge away from a vertex, as role sees them at the instant."""
        spec, run = self._spec_now(), self._run({"role": role, "as_of": as_of, "known_at": known_at})
        with self._open() as conn:
            b = backend.for_connection(conn, self.graph)
            if explore.is_table_store(b):
                with self._reader(b, spec, run) as r:
                    out = explore.neighbours(r, label, key)
            else:
                out = self._neighbours_cypher(spec, label, key, run)
        if out is None:
            raise DashboardError("no such vertex that this role may see at that instant")
        return _json({"run": run, "graph": out})

    def search(self, text: str, role: str | None = None, as_of: str | None = None,
               known_at: str | None = None) -> dict[str, Any]:
        """Vertices whose name, title, id or key contains the text, as role sees them at the instant."""
        spec, run = self._spec_now(), self._run({"role": role, "as_of": as_of, "known_at": known_at})
        text = text.strip()
        if not text:
            return {"found": []}
        with self._open() as conn:
            b = backend.for_connection(conn, self.graph)
            if explore.is_table_store(b):
                with self._reader(b, spec, run) as r:
                    return _json({"found": explore.search(r, text)})
        found: list[dict[str, Any]] = []
        for l in spec.vertices():
            try:
                rows = self._ask(f"MATCH (n:{l.name}) WHERE toLower(toString(n.name)) CONTAINS {_cypher_text(text.lower())} "
                                 f"OR n._key CONTAINS {_cypher_text(text)} RETURN properties(n) LIMIT {explore.MAX_FOUND}",
                                 ["p"], run)
            except ToolError:
                continue
            found += [explore.drawn(l, r["p"]) for r in rows]
        return {"found": found[:explore.MAX_FOUND]}

    @contextmanager
    def _reader(self, b, spec: Spec, run: dict[str, Any]):
        """explore.reading at the run's role and instant, with errors worded for the page."""
        try:
            as_of = instants.resolve(b.conn, self.graph, run["as_of"], run["role"])
            with explore.reading(b, spec, run["role"], as_of, run["known_at"]) as r:
                yield r
        except (backend.BackendError, instants.InstantError) as e:
            denied = "permission denied: " if isinstance(e, backend.PermissionDenied) else ""
            raise DashboardError(denied + str(e)) from e
        except psycopg.Error as e:
            raise DashboardError(e.diag.message_primary or str(e)) from e

    def activity(self, role: str | None = None) -> dict[str, Any]:
        """How many vertices each of the newest loads added, removed and changed in the role's view."""
        loads, whole, _ = self._each_load(role, ACTIVITY_SECONDS, edges=False)
        kinds = ("added", "removed", "changed")
        return _json({"loads": [{"as_of": l["as_of"], **{k: sum(c[k] for c in l["labels"].values()) for k in kinds}}
                                for l in loads], "partial": not whole})

    def load_changes(self, role: str | None = None) -> dict[str, Any]:
        """What each of the newest loads added, removed and changed, per label, in the role's view.

        Counted from what the role itself reads at the two instants, never from what the load recorded: that counts
        rows of labels, and of regions, the role may not see. A label it may not read is not even named.
        """
        loads, whole, names = self._each_load(role, LOAD_CHANGES_SECONDS, edges=True)
        return _json({"loads": loads, "labels": [{"label": n, "kind": "edge" if e else "vertex"} for n, e in names],
                      "partial": not whole, "viewing_as": role})

    def _each_load(self, role: str | None, seconds: float, edges: bool,
                   ) -> tuple[list[dict[str, Any]], bool, list[tuple[str, bool]]]:
        """(the newest loads with their changes per label, whether that is all of them, the labels the role reads)."""
        from . import changes
        role = self._as(role)
        line = self.timeline(role, 1000)
        loads = [e for e in line["events"] if e["kind"] == "load"]  # newest first
        out: list[dict[str, Any]] = []
        names: list[tuple[str, bool]] = []
        started = time.monotonic()
        try:
            with self.tools._connect(role) as conn:
                conn.execute(f"SET statement_timeout = '{int(seconds * 1000)}ms'")
                b = backend.for_connection(conn, self.graph)
                if not explore.is_table_store(b):  # a past instant of the other stores is a copy to build
                    return [], False, []
                names = [(n, e) for n, e in b.readable_labels(self.graph) if edges or not e]
                for e, before in zip(loads[:ACTIVITY_LOADS], [*loads[1:], None]):
                    if time.monotonic() - started > seconds or not names or (before is None and line["more"]):
                        break
                    one: dict[str, Any] = {"as_of": e["as_of"], "loaded_at": e["loaded_at"], "before": before and before["as_of"]}
                    if before is None:  # the first load added everything it brought
                        hidden = changes._unreadable(b, self.graph, _at(e["as_of"]))
                        with explore.reading(b, Spec(graph=self.graph, version=0, schema=""), None, _iso(_at(e["as_of"]))) as r:
                            counts = {}
                            for n in (n for n, _ in names if n not in hidden):
                                left = max(1, int((seconds - time.monotonic() + started) * 1000))  # reading() gives each 15 s
                                r.conn.execute(f"SET LOCAL statement_timeout = '{left}ms'")
                                counts[n] = r.count(n)
                        pruned = instants.thinned(conn, self.graph, _at(e["as_of"])) is not None
                        one |= {"pruned": pruned, "incomplete": []}
                        one |= {"labels": {n: {"kind": "edge" if edge else "vertex", "added": counts[n], "removed": 0,
                                               "changed": 0} for n, edge in names if counts.get(n)},
                                "not_compared": sorted(n for n, _ in names if n in hidden)}
                    else:
                        found = changes.compare(conn, self.graph, _at(before["as_of"]), _at(e["as_of"]), [n for n, _ in names], 1)
                        one |= {k: found[k] for k in ("labels", "not_compared", "incomplete")} | {"pruned": "warnings" in found}
                    out.append(one)
        except (backend.BackendError, instants.InstantError):
            pass  # too slow or not readable: the loads that are ready
        except psycopg.errors.InsufficientPrivilege:
            return [], True, []  # a role that reads nothing here
        except psycopg.Error as e:
            raise DashboardError(e.diag.message_primary or str(e)) from e
        return out, len(out) == len(loads) and not line["more"], names

    def changes(self, a: str, b: str | None = None, role: str | None = None) -> dict[str, Any]:
        """What role sees added, removed and changed from instant a to instant b."""
        try:
            return self.tools.changes(a, b or None, limit=MAX_CHANGES, role=self._as(role)) | {"viewing_as": role}
        except ToolError as e:
            raise DashboardError(str(e)) from e
        except psycopg.errors.InsufficientPrivilege:  # an approver, say: a role that reads nothing here sees no change
            return {"graph": self.graph, "from": a, "to": b, "labels": {}, "changes": [], "truncated": False,
                    "incomplete": [], "not_compared": [], "viewing_as": role}
        except psycopg.Error as e:
            raise DashboardError(e.diag.message_primary or str(e)) from e

    def _ask(self, cypher: str, cols: list[str], run: dict[str, Any]) -> list[dict[str, Any]]:
        # the LIMIT in the query keeps the database from sending more than is drawn
        return self.tools.query(cypher, cols, run["as_of"], MAX_EDGES + 1, role=run["role"], known_at=run["known_at"])["rows"]

    def _graph(self, spec: Spec, labels: list[str], run: dict[str, Any], limit: int | None = None) -> dict[str, Any]:
        """Vertices of the labels and edges between them that the run can see, keyed by source key."""
        with self._open() as conn:
            b = backend.for_connection(conn, self.graph)
            if explore.is_table_store(b):
                try:
                    with self._reader(b, spec, run) as r:
                        return explore.sample(r, labels, limit or MAX_DRAW * len(labels))
                except DashboardError as e:
                    if not str(e).startswith("permission denied"):
                        raise
                    return {"labels": labels, "vertices": [], "edges": [], "truncated": [],
                            "denied": [{"label": l, "reason": str(e)} for l in labels]}
        return self._graph_cypher(spec, labels, run)

    def _graph_cypher(self, spec: Spec, labels: list[str], run: dict[str, Any]) -> dict[str, Any]:
        """_graph for a store outside PostgreSQL."""
        names = [l for l in labels if l in spec.labels and not spec.labels[l].is_edge]
        vertices, edges, denied, truncated = [], [], [], []
        kept: dict[str, list[str]] = {}
        for name in names:
            try:
                rows = self._ask(f"MATCH (n:{name}) RETURN properties(n) ORDER BY n._key LIMIT {MAX_DRAW + 1}", ["p"], run)
            except ToolError as e:
                denied.append({"label": name, "reason": str(e)})
                continue
            if len(rows) > MAX_DRAW:  # a sample: a missing vertex may be visible, only not drawn
                truncated.append(name)
                rows = rows[:MAX_DRAW]
            kept[name] = [str((r["p"] if isinstance(r["p"], dict) else {}).get("_key")) for r in rows]
            vertices += [explore.drawn(spec.labels[name], r["p"]) for r in rows]
        for e in spec.edges():
            if kept.get(e.from_label) and kept.get(e.to_label):
                try:  # only the edges between drawn vertices, with their own cap
                    rows = self._ask(f"MATCH (a:{e.from_label})-[:{e.name}]->(b:{e.to_label}) "
                                     f"WHERE a._key IN {_cypher_list(kept[e.from_label])} "
                                     f"AND b._key IN {_cypher_list(kept[e.to_label])} "
                                     f"RETURN a._key, b._key LIMIT {MAX_EDGES + 1}", ["a", "b"], run)
                except ToolError:
                    continue  # an endpoint label is denied: so is the edge
                if len(rows) > MAX_EDGES:
                    truncated.append(e.name)
                    rows = rows[:MAX_EDGES]
                edges += [{"label": e.name, "from": [e.from_label, str(r["a"])], "to": [e.to_label, str(r["b"])]}
                          for r in rows]
        return {"labels": names, "vertices": vertices, "edges": edges, "denied": denied, "truncated": truncated}

    def _vertex_cypher(self, spec: Spec, label: str, key: str, run: dict[str, Any]) -> dict[str, Any] | None:
        try:
            rows = self._ask(f"MATCH (n:{label}) WHERE n._key = {_cypher_text(key)} RETURN properties(n) LIMIT 1", ["p"], run)
        except ToolError as e:
            raise DashboardError(str(e)) from e
        return explore.drawn(spec.labels[label], rows[0]["p"]) if rows else None

    def _neighbours_cypher(self, spec: Spec, label: str, key: str, run: dict[str, Any]) -> dict[str, Any] | None:
        if label not in spec.labels or spec.labels[label].is_edge:
            return None
        me = self._vertex_cypher(spec, label, key, run)
        if me is None:
            return None
        vertices, edges, truncated = [me], [], []
        for e in spec.edges():
            for out, mine, other in ((True, e.from_label, e.to_label), (False, e.to_label, e.from_label)):
                if mine != label:
                    continue
                arrow = f"-[:{e.name}]->" if out else f"<-[:{e.name}]-"
                try:
                    rows = self._ask(f"MATCH (a:{label}){arrow}(b:{other}) WHERE a._key = {_cypher_text(key)} "
                                     f"RETURN properties(b) LIMIT {explore.MAX_NEIGHBOURS + 1}", ["p"], run)
                except ToolError:
                    continue
                if len(rows) > explore.MAX_NEIGHBOURS:
                    truncated.append(e.name)
                for r in rows[:explore.MAX_NEIGHBOURS]:
                    v = explore.drawn(spec.labels[other], r["p"])
                    ends = [[label, key], [other, v["key"]]]
                    vertices.append(v)
                    edges.append({"label": e.name, "from": ends[not out], "to": ends[out]})
        return {"vertices": vertices, "edges": edges, "truncated": truncated}

    def scenarios(self) -> dict[str, Any]:
        if self._scenarios is not None:
            return {"source": "file", "scenarios": self._scenarios}
        return {"source": "derived", "scenarios": self._derived()}

    def _derived(self) -> list[dict[str, Any]]:
        """Scenarios from the applied spec and the load log, for a graph without a scenarios file."""
        with self._open() as conn:
            spec = self._spec(conn)
            try:
                loads = conn.execute("SELECT as_of, loaded_at FROM governed_ontology.load_log "
                                     "WHERE graph = %s ORDER BY as_of", (self.graph,)).fetchall()
            except psycopg.Error:
                loads = []
        if spec is None:
            return []
        # a plain reader's spec has no reader lists: the roles it can act as, as Data.roles offers
        readers = [r for r in self.roles() if self._may_view(r)] or [self.person]
        count = SQL_COUNT if self.tools.store() == "postgres" else CYPHER_COUNT
        first = spec.edges()[0] if spec.edges() else None
        draw = [first.from_label, first.to_label] if first else [l.name for l in spec.vertices()][:2]
        out = [{"title": "Access by role", "cypher": count, "columns": ["label", "n"], "labels": draw,
                "description": "The same query as each reader of the applied spec. Grants decide which labels "
                               "a role may read, row ACLs which rows.",
                "runs": [{"label": r, "role": r, "as_of": None, "known_at": None} for r in readers][:MAX_RUNS]}]
        if readers and loads:
            role = readers[0]
            out.append({"title": "Valid time (as_of)", "cypher": count, "columns": ["label", "n"], "labels": draw,
                        "description": f"As {role}, the graph as it was at each load's valid time.",
                        "runs": [{"label": f"as of {t.date()}", "role": role, "as_of": t.isoformat(), "known_at": None}
                                 for t, _ in loads][-MAX_RUNS:]})
            last = loads[-1][0].isoformat()
            runs = [{"label": f"known before the {t.date()} load", "role": role, "as_of": last,
                     "known_at": at.isoformat()} for t, at in loads[1:]][-(MAX_RUNS - 1):]
            runs.append({"label": "known now", "role": role, "as_of": last, "known_at": None})
            out.append({"title": "Transaction time (known_at)", "cypher": count, "columns": ["label", "n"],
                        "labels": draw,
                        "description": f"As {role}, valid time {loads[-1][0].date()}, as the graph stood before "
                                       "each later load ran and now.",
                        "runs": runs})
        return out


def _cypher_text(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _cypher_list(values: list[str]) -> str:
    return "[" + ", ".join(_cypher_text(v) for v in values) + "]"


CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml", ".txt": "text/plain; charset=utf-8"}


@cache
def web_files() -> dict[str, bytes]:
    """The app's files by path: index.html, and app/... for what it loads."""
    root = resources.files("governed_ontology").joinpath("web")
    out: dict[str, bytes] = {}

    def walk(folder, prefix: str) -> None:
        for f in folder.iterdir():
            if f.is_dir():
                walk(f, f"{prefix}{f.name}/")
            elif Path(f.name).suffix in CONTENT_TYPES:
                out[prefix + f.name] = f.read_bytes()
    walk(root, "")
    return out


def page() -> bytes:
    return web_files()["index.html"]


def export(dsn: str, graph: str, out: str, scenarios: str | None = None, max_age: str | None = None) -> list[str]:
    """Write the page and every answer it asks for into OUT, for a static host such as GitHub Pages.

    The answers are fixed: the page reads data/<name>.json instead of the API, offers the exported roles
    and instants, and shows each scenario as it was when exported.
    """
    data = Data(dsn, graph, load_scenarios(scenarios) if scenarios else None, max_age)
    sc = data.scenarios()
    # in the order the scenarios first use them, so View as opens on the first scenario's role
    roles = list(dict.fromkeys(r["role"] for s in sc["scenarios"] for r in s["runs"] if r.get("role"))) or None
    files: dict[str, Any] = {"overview": data.overview(), "versions": data.versions(), "history": data.history(),
                             "matrix": data.matrix(roles), "matrix-audit": data.matrix(roles, with_audit=True),
                             "scenarios": sc}
    if not roles:  # else the page asks as a role, and the login's own view, with errors, stays out of the copy
        files["loads"] = data.loads(only=True)
    for role in roles or []:  # the page's View as offers exactly these roles
        files[f"overview-{role}"] = data.overview(role)
        files[f"history-{role}"] = data.history(role)
        files[f"loads-{role}"] = data.loads(role, only=True)
    matrices: dict[str, Any] = {}  # by instant: the roles share most of them

    def matrix_at(at: str) -> Any:
        if at not in matrices:
            matrices[at] = data.matrix(roles, at, with_audit=True)
        return matrices[at]
    for role in roles or [None]:
        suffix = f"-{role}" if role else ""
        files[f"access{suffix}-now"] = data.access(role, offered=roles)
        try:
            line = data.timeline(role, STATIC_INSTANTS)
            instants = dict.fromkeys(e["as_of"] for e in line["events"])
            graphs = [{"graph": data.graph_at(role, at), "overview": data.overview(role, at), "matrix": matrix_at(at),
                       "access": data.access(role, at, roles)} for at in instants]
            files[f"activity{suffix}"], files[f"load-changes{suffix}"] = data.activity(role), data.load_changes(role)
        except DashboardError as e:  # no past instants (memgraph), or a role that may open none
            graphs = []
            line = {"events": [], "more": False, "note": str(e)}
            files[f"load-changes{suffix}"] = {"loads": [], "labels": [], "partial": False, "viewing_as": role}
        files[f"timeline{suffix}"] = line
        files[f"graph{suffix}-now"] = data.graph_at(role)
        for i, answers in enumerate(graphs):
            files |= {f"{name}{suffix}-{i}": answer for name, answer in answers.items()}
        # the page offers these pairs, older first; approvals and applies change no row
        pairs = list(dict.fromkeys(e["as_of"] for e in line["events"] if e["kind"] in ("load", "tag")))[:STATIC_COMPARED]
        for j, b in enumerate(pairs):
            for i, a in enumerate(pairs[j + 1:], j + 1):
                files[f"changes{suffix}-{i}-{j}"] = data.changes(a, b, role)
        if bars := files.get(f"load-changes{suffix}"):  # only loads whose graph is in the copy
            loads = [l for l in bars["loads"] if l["as_of"] in pairs and l["before"] in (None, *pairs)]
            files[f"load-changes{suffix}"] = bars | {"loads": loads,
                                                     "partial": bars["partial"] or len(loads) < len(bars["loads"])}
    files["static"] = {"roles": roles or []}
    files["session"] = data.session() | {"roles": roles or [], "start_as": (roles or [None])[0]}
    vs = [v["version"] for v in files["versions"]["versions"]]
    for a in vs:
        for b in vs:
            files[f"diff-{a}-{b}"] = data.diff(a, b)
    for i, s in enumerate(sc["scenarios"]):
        files[f"compare-{i}"] = data.compare(s["cypher"], s["columns"], s["runs"], s["labels"])
    root = Path(out)
    (root / "data").mkdir(parents=True, exist_ok=True)
    for old in (root / "data").glob("*.json"):  # a reused folder must not keep answers from an earlier export
        old.unlink()
    for name, obj in files.items():
        (root / "data" / f"{name}.json").write_text(json.dumps(obj, ensure_ascii=False, default=str), encoding="utf-8")
    app = {name: body for name, body in web_files().items() if name != "index.html"}
    for name, body in app.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(body)
    html = page().decode()
    assert '<html lang="en">' in html
    (root / "index.html").write_text(html.replace('<html lang="en">', '<html lang="en" data-static="1">', 1), encoding="utf-8")
    return ["index.html", *app, *(f"data/{n}.json" for n in files)]


LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


def check_allowed_host(value: str) -> str:
    """A loopback HOST:PORT the browser may use, e.g. a port-forward on another local port."""
    host, _, port = value.rpartition(":")
    if host not in LOOPBACK_NAMES or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"--allowed-host {value!r}: give a loopback HOST:PORT "
                         f"({', '.join(LOOPBACK_NAMES)} with a port), such as localhost:9000")
    return f"{host}:{int(port)}"


def make_handler(fixed: Data | None, port: int, extra_hosts: tuple[str, ...] = (), gate=None, public_host: str | None = None):
    """The server's request handler. With a gate (start.Start, teams.Team) a request also needs its session, the graph
    is the one the gate shows to that session, and the gate's own questions and actions are answered too."""
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", *(check_allowed_host(h) for h in extra_hosts)}
    # a browser drops the default port 80 from Host, so localhost:80 also arrives as plain localhost
    allowed_hosts |= {h.rsplit(":", 1)[0] for h in allowed_hosts if h.endswith(":80")}

    if public_host:
        allowed_hosts.add(public_host)

    class Handler(BaseHTTPRequestHandler):
        server_version = "governed-ontology"
        timeout = 60  # a connection that sends nothing does not hold its thread

        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str, **headers: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
                             "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any, **headers: str) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json", **headers)

        def _guard(self, api: bool) -> bool:
            if self.headers.get("Host", "").lower() not in allowed_hosts:
                self._send(403, b"forbidden host", "text/plain")
                return False
            if api and self.headers.get(HEADER) != "1":
                self._send(403, b"missing header", "text/plain")
                return False
            return True

        def _inside(self, u) -> bool:
            """Past the gate, if there is one. The Host is checked first: a wrong one learns nothing."""
            if gate is None:
                return True
            if not self._guard(api=False):
                return False
            answer = gate.admit(self.command, u, self.headers.get("Cookie", ""))
            if answer is None:
                return True
            code, body, headers = answer
            if isinstance(body, dict):
                self._json(code, body, **headers)
            else:
                self._send(code, body.encode(), "text/html; charset=utf-8", **headers)
            return False

        def do_GET(self):
            u = urlparse(self.path)
            if gate and gate.healthy and u.path == "/healthz":  # a probe has neither a session nor our Host
                ok = gate.healthy()
                self._json(200 if ok else 503, {"ok": ok})
                return
            if not self._inside(u):
                return
            data = gate.shown(self.headers.get("Cookie", "")) if gate else fixed
            name = "index.html" if u.path == "/" else u.path[1:]
            if name in web_files():
                if self._guard(api=False):
                    body = web_files()[name]
                    if gate and name == "index.html":
                        mark = gate.mark(self.headers.get("Cookie", ""))
                        body = body.replace(b'<html lang="en">', b'<html lang="en" %s>' % mark, 1)
                    self._send(200, body, CONTENT_TYPES[Path(name).suffix])
                return
            if not self._guard(api=True):
                return
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            try:
                seen = q.get("role"), q.get("as_of"), q.get("known_at")
                if gate and u.path in gate.questions:
                    out = gate.questions[u.path]()
                elif data is None:
                    raise DashboardError("No graph is open.")
                elif u.path == "/api/session":
                    out = data.session()
                elif u.path == "/api/activity":
                    out = data.activity(q.get("role"))
                elif u.path == "/api/load-changes":
                    out = data.load_changes(q.get("role"))
                elif u.path == "/api/access":
                    out = data.access(q.get("role"), q.get("as_of"))
                elif u.path == "/api/node":
                    out = data.node(q["label"], q["key"], *seen)
                elif u.path == "/api/neighbours":
                    out = data.neighbours(q["label"], q["key"], *seen)
                elif u.path == "/api/search":
                    out = data.search(q.get("q", ""), *seen)
                elif u.path == "/api/overview":
                    out = data.overview(q.get("role"), q.get("as_of"))
                elif u.path == "/api/matrix":
                    roles = [r for r in q.get("roles", "").split(",") if r] or None
                    out = data.matrix(roles, q.get("as_of"), q.get("audit") == "1")
                elif u.path == "/api/versions":
                    out = data.versions()
                elif u.path == "/api/diff":
                    out = data.diff(int(q["from"]), int(q["to"]))
                elif u.path == "/api/history":
                    out = data.history(q.get("role"))
                elif u.path == "/api/loads":
                    out = data.loads(q.get("role"))
                elif u.path == "/api/timeline":
                    out = data.timeline(q.get("role"), int(q.get("limit", 100)))
                elif u.path == "/api/changes":
                    out = data.changes(q["from"], q.get("to"), q.get("role"))
                elif u.path == "/api/graph":
                    labels = [l for l in q.get("labels", "").split(",") if _IDENT.match(l)] or None
                    out = data.graph_at(q.get("role"), q.get("as_of"), labels, q.get("known_at"))
                elif u.path == "/api/scenarios":
                    out = data.scenarios()
                else:
                    self._json(404, {"error": "not found"})
                    return
                self._json(200, out)
            except KeyError as e:
                self._json(400, {"error": f"missing {e.args[0]}"})
            except (DashboardError, ValueError) as e:
                self._json(400, {"error": str(e)})
            except Exception as e:  # a store or driver error: say why, instead of closing the connection
                self._json(502, {"error": gate.clean(e) if gate else f"the graph cannot be read: {runs.error_text(e)}"})

        def _act(self, action) -> None:
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 100_000)
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise DashboardError("send a JSON object")
                out, headers = action(body, self.headers.get("Cookie", ""))
                self._json(200, out, **headers)
            except (DashboardError, json.JSONDecodeError) as e:
                self._json(400, {"error": str(e)})
            except Exception as e:
                self._json(502, {"error": gate.clean(e)})

        def do_POST(self):
            if not self._inside(urlparse(self.path)) or not self._guard(api=True):
                return
            path = urlparse(self.path).path
            if gate and path in gate.actions:
                self._act(gate.actions[path])
                return
            data = gate.shown(self.headers.get("Cookie", "")) if gate else fixed
            if data is None or path not in ("/api/query", "/api/compare"):
                self._json(404, {"error": "not found"})
                return
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 100_000)
                body = json.loads(self.rfile.read(n) or b"{}")
                cols = body.get("columns") or ""
                cols = [c.strip() for c in (cols if isinstance(cols, list) else cols.split(",")) if c.strip()] or None
                if path == "/api/compare":
                    labels = [l for l in (body.get("labels") or []) if isinstance(l, str) and _IDENT.match(l)]
                    self._json(200, data.compare(body.get("cypher", ""), cols, body.get("runs") or [], labels))
                else:
                    self._json(200, data.query(body.get("cypher", ""), body.get("as_of"), body.get("role"), cols,
                                               body.get("known_at")))
            except (DashboardError, ValueError) as e:
                self._json(400, {"error": str(e)})
            except Exception as e:
                self._json(502, {"error": gate.clean(e) if gate else f"the graph cannot be read: {runs.error_text(e)}"})

    return Handler


def serve(dsn: str, graph: str, port: int = 8765, scenarios: str | None = None,
          allowed_hosts: tuple[str, ...] = (), max_age: str | None = None) -> ThreadingHTTPServer:
    """Serve on 127.0.0.1 only. allowed_hosts adds loopback HOST:PORT values the Host header may carry."""
    for h in allowed_hosts:
        check_allowed_host(h)  # before binding, so a bad value leaves no open port
    loaded = load_scenarios(scenarios) if scenarios else None
    server = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    # build the handler after binding, so port 0 (any free port) gets the right Host check
    server.RequestHandlerClass = make_handler(Data(dsn, graph, loaded, max_age), server.server_address[1], tuple(allowed_hosts))
    return server
