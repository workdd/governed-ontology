"""A local, read-only dashboard for a governed graph.

``governed-ontology dashboard --graph G`` serves one page on 127.0.0.1. Every
number on it comes from the database as a role sees it:

* the login role by default;
* another role when the viewer picks one, through ``SET LOCAL ROLE``, which
  PostgreSQL allows only when the login is a member of that role.

Scenarios run one Cypher query several times side by side, each run under its own
role, ``as_of`` and ``known_at``, and show the settings each run used. Without a
scenarios file they are derived from the applied spec and the load log.

Nothing on the page writes. The server answers only requests addressed to the
loopback host and JSON requests carrying its own header, so another site open in
the same browser cannot read or drive it.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import psycopg

from . import backend, db, governance, instants, runs
from .mcp_server import ToolError, Tools, _json
from .policy import qi
from .spec import Spec, SpecError
from .spec import diff as spec_diff
from .sqltext import ql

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


def _role(value: str | None) -> str | None:
    if value and not _IDENT.match(value):
        raise DashboardError("role must be a plain identifier")
    return value or None


MAX_RUNS = 6
MAX_DRAW = 40  # vertices per label drawn in a scenario column
MAX_CHANGES = 200  # changes listed between two instants; all are counted
STATIC_COMPARED = 8  # newest instants a static copy can compare with each other
MAX_LABELS = 6  # vertex labels drawn when an instant is opened, unless the page names them
STATIC_INSTANTS = 12  # loads and approvals a static copy can open, besides every tag
MAX_EDGES = 400  # edges per edge label among the drawn vertices


def load_scenarios(path: str) -> list[dict[str, Any]]:
    """Read a scenarios file: a JSON list of {title, description?, cypher, columns, runs}.

    Each run is {label, role?, as_of?, known_at?}.
    """
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    if not isinstance(raw, list):
        raise DashboardError("a scenarios file holds a JSON list")
    out = []
    for i, sc in enumerate(raw):
        if not isinstance(sc, dict) or not sc.get("title") or not sc.get("cypher") or not sc.get("runs"):
            raise DashboardError(f"scenario {i}: needs title, cypher and runs")
        cols = sc.get("columns") or ["result"]
        labels = sc.get("labels") or []
        if not isinstance(labels, list) or not all(isinstance(l, str) and _IDENT.match(l) for l in labels):
            raise DashboardError(f"scenario {i}: labels is a list of label names")
        out.append({"title": str(sc["title"]), "description": str(sc.get("description", "")), "labels": labels,
                    "cypher": str(sc["cypher"]), "columns": cols if isinstance(cols, list) else str(cols).split(","),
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


class Data:
    """What the page shows. Each method opens its own short connection."""

    def __init__(self, dsn: str, graph: str, scenarios: list[dict[str, Any]] | None = None, max_age: str | None = None):
        self.dsn, self.graph, self.max_age = dsn, graph, max_age
        self.tools = Tools(dsn, graph)
        self._scenarios = scenarios

    def _spec(self, conn) -> Spec | None:
        try:
            return governance.readable_spec(conn, self.graph)
        except (governance.GovernanceError, psycopg.Error, SpecError):
            return None

    def _count(self, conn, label: str, edge: bool, role: str | None, at: datetime | None) -> int | None:
        """Rows of a label visible to the role at the time; None when the role may not read it."""
        try:
            return backend.for_connection(conn, self.graph).count(label, edge, graph=self.graph, role=role or None,
                                                                  as_of=at.isoformat() if at else None)
        except backend.PermissionDenied:
            return None

    def overview(self, role: str | None = None, as_of: str | None = None) -> dict[str, Any]:
        role, at = _role(role), _ts(as_of)
        who = self.tools.whoami()
        with db.connect(self.dsn) as conn:
            spec = self._spec(conn)
            bypass, = conn.execute(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = %s", (role or who["user"],)).fetchone()
            last, last_error = None, None
            try:
                last = conn.execute(
                    "SELECT as_of, loaded_at, loaded_by, ontology_version FROM governed_ontology.load_log "
                    "WHERE graph = %s ORDER BY as_of DESC LIMIT 1", (self.graph,)).fetchone()
            except psycopg.errors.UndefinedTable:
                pass  # nothing was ever loaded into this database
            except psycopg.errors.InsufficientPrivilege:
                last_error = "no access to governed_ontology.load_log"
            except psycopg.Error as e:
                last_error = e.diag.message_primary or type(e).__name__
            labels = []
            for l in (spec.labels.values() if spec else []):
                labels.append({
                    "label": l.name, "kind": "edge" if l.is_edge else "vertex", "table": l.table,
                    "readers": l.readers, "row_acl": l.row_acl.describe() if l.row_acl else None,
                    "inferred": bool(getattr(l, "inferred", None)),
                    "from": l.from_label, "to": l.to_label,
                    "visible": self._count(conn, l.name, l.is_edge, role, at),
                })
        return _json({
            "graph": self.graph, "login": who["user"], "member_of": who["member_of"],
            "viewing_as": role or who["user"], "bypasses_rls": bool(bypass), "as_of": at.isoformat() if at else "now",
            "applied_version": spec.version if spec else None,
            "approvers": spec.approvers if spec else [], "vle_roles": spec.vle_roles if spec else [],
            "last_load": dict(zip(("as_of", "loaded_at", "loaded_by", "ontology_version"), last)) if last else None,
            "last_load_error": last_error,
            "labels": labels,
        })

    def roles(self) -> list[str]:
        """Roles named in the applied spec: readers, approvers, row ACL patterns are left out."""
        with db.connect(self.dsn) as conn:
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
        with db.connect(self.dsn) as conn:
            spec = self._spec(conn)
            if spec is None:
                raise DashboardError(f"{self.graph} has no applied version")
            rows = []
            for r in roles:
                try:
                    with conn.transaction():
                        conn.execute(f"SET LOCAL ROLE {qi(r)}")
                    switch = True
                except psycopg.Error:
                    switch = False
                cells = {l.name: (self._count(conn, l.name, l.is_edge, r, at) if switch else "n/a")
                         for l in spec.labels.values()}
                rows.append({"role": r, "can_view_as": switch, "cells": cells})
            leaks: dict[str, Any] = {}
            audit_error = None
            if with_audit:
                try:
                    for res in backend.for_connection(conn, self.graph).audit(spec, [r for r in roles], at):
                        cell = leaks.setdefault(res.role, {})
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
                      "audit": leaks if with_audit else None, "audit_error": audit_error})

    def versions(self) -> dict[str, Any]:
        return {"versions": self.tools.versions()}

    def diff(self, a: int, b: int) -> dict[str, Any]:
        with db.connect(self.dsn) as conn:
            try:
                old, new = governance.get_spec(conn, self.graph, a), governance.get_spec(conn, self.graph, b)
            except governance.GovernanceError as e:
                raise DashboardError(str(e)) from e
        return {"changes": [{"kind": c.kind, "label": c.label, "detail": c.detail,
                             "widens_access": c.widens_access, "inferred": getattr(c, "inferred", False)}
                            for c in spec_diff(old, new)]}

    def history(self, role: str | None = None) -> dict[str, Any]:
        role = _role(role)
        with db.connect(self.dsn) as conn:
            spec = self._spec(conn)
            try:
                loads = conn.execute(
                    "SELECT as_of, loaded_at, loaded_by, ontology_version, stats FROM governed_ontology.load_log "
                    "WHERE graph = %s ORDER BY as_of", (self.graph,)).fetchall()
            except psycopg.Error as e:
                raise DashboardError(f"cannot read the load log: {e.diag.message_primary}") from e
            series: dict[str, list[int | None]] = {}
            for l in (spec.vertices() if spec else []):
                series[l.name] = [self._count(conn, l.name, False, role, t[0]) for t in loads]
        keys = ("as_of", "loaded_at", "loaded_by", "ontology_version", "stats")
        return _json({"loads": [dict(zip(keys, r)) for r in loads], "series": series,
                      "viewing_as": role})

    def loads(self, role: str | None = None, only: bool = False) -> dict[str, Any]:
        """Schedule, freshness and load runs of every graph in the database whose runs the role may see.

        Row-level security on governed_ontology.load_run decides that: its owner and each graph's approvers.
        With only, this dashboard's graph alone (a static copy must not name the others).
        """
        role = _role(role)
        with db.connect(self.dsn) as conn:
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
              known_at: str | None = None) -> dict[str, Any]:
        try:
            return self.tools.query(cypher, columns, as_of or None, 200, role=_role(role), known_at=known_at or None)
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
            with db.connect(self.dsn) as conn:
                spec = self._spec(conn)
        out = []
        for run in [_run(r) for r in runs][:MAX_RUNS]:
            res: dict[str, Any] = {**run, "settings": settings(run)}
            try:
                q = self.tools.query(cypher, columns, run["as_of"], 50, role=run["role"], known_at=run["known_at"])
                res.update(rows=q["rows"], truncated=q.get("truncated", False))
            except ToolError as e:
                res["error"] = str(e)
            if spec is not None:
                res["graph"] = self._graph(spec, labels, run)
            out.append(res)
        return {"runs": out}

    def timeline(self, role: str | None = None, limit: int = 100) -> dict[str, Any]:
        """Loads, approvals and tags as role may see them; each can be opened with graph()."""
        try:
            return self.tools.timeline(limit=limit, role=_role(role)) | {"viewing_as": role}
        except ToolError as e:
            raise DashboardError(str(e)) from e

    def graph_at(self, role: str | None = None, as_of: str | None = None, labels: list[str] | None = None) -> dict[str, Any]:
        """The graph of one instant as role sees it: the labels asked for, else those it reads, a few of them."""
        role = _role(role)
        with db.connect(self.dsn) as conn:
            spec = self._spec(conn)
        if spec is None:
            raise DashboardError(f"{self.graph} has no applied version")
        self._refuse_every_version(role)
        run = _run({"label": "", "role": role, "as_of": as_of or None})
        g = self._graph(spec, labels or [l.name for l in spec.vertices()][:MAX_LABELS], run)
        if not labels:  # a label this role may not read has nothing to draw
            denied = {d["label"] for d in g["denied"]}
            g["labels"] = [l for l in g["labels"] if l not in denied]
        g["left_out"] = [] if labels else [l.name for l in spec.vertices()][MAX_LABELS:]
        with db.connect(self.dsn) as conn:
            near = instants.thinned(conn, self.graph, run["as_of"], role=role)
        return _json({"run": run, "graph": g, "warning": instants.warning(run["as_of"], near) if near is not None else None})

    def changes(self, a: str, b: str | None = None, role: str | None = None) -> dict[str, Any]:
        """What role sees added, removed and changed from instant a to instant b."""
        try:
            return self.tools.changes(a, b or None, limit=MAX_CHANGES, role=_role(role)) | {"viewing_as": role}
        except ToolError as e:
            raise DashboardError(str(e)) from e
        except psycopg.Error as e:
            raise DashboardError(e.diag.message_primary or str(e)) from e

    def _refuse_every_version(self, role: str | None) -> None:
        """A login that row-level security does not filter reads all versions at once, not those of an instant."""
        if self.tools.store() not in ("age", "postgres"):
            return
        with db.connect(self.dsn) as conn:
            parent = f"{qi(self.graph)}.{qi(backend.BACKENDS[self.tools.store()].dialect.vparent)}"
            try:
                with conn.transaction():
                    if role:
                        conn.execute(f"SET LOCAL ROLE {qi(role)}")
                    active, who = conn.execute("SELECT row_security_active(%s), current_user", (parent,)).fetchone()
            except psycopg.Error as e:
                raise DashboardError(e.diag.message_primary or str(e)) from e
        if not active:
            raise DashboardError(f"{who} bypasses row-level security and reads every version at once: pick a role in View as")

    def _graph(self, spec: Spec, labels: list[str], run: dict[str, Any]) -> dict[str, Any]:
        """Vertices of the labels and edges between them that the run can see, keyed by source key."""
        if self.tools.store() == "postgres":
            return self._graph_sql(spec, labels, run)

        def ask(cypher: str, cols: list[str]) -> list[dict[str, Any]]:
            # the LIMIT in the query keeps the database from sending more than is drawn
            return self.tools.query(cypher, cols, run["as_of"], MAX_EDGES + 1, role=run["role"],
                                    known_at=run["known_at"])["rows"]

        def cypher_list(values: list[str]) -> str:
            return "[" + ", ".join("'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'" for v in values) + "]"

        names = [l for l in labels if l in spec.labels and not spec.labels[l].is_edge]
        vertices, edges, denied, truncated = [], [], [], []
        kept: dict[str, list[str]] = {}
        for name in names:
            lab = spec.labels[name]
            try:
                rows = ask(f"MATCH (n:{name}) RETURN properties(n) ORDER BY n._key LIMIT {MAX_DRAW + 1}", ["p"])
            except ToolError as e:
                denied.append({"label": name, "reason": str(e)})
                continue
            if len(rows) > MAX_DRAW:  # a sample: a missing vertex may be visible, only not drawn
                truncated.append(name)
                rows = rows[:MAX_DRAW]
            kept[name] = []
            for r in rows:
                kept[name].append(str((r["p"] if isinstance(r["p"], dict) else {}).get("_key")))
                vertices.append(_drawn(lab, r["p"]))
        for e in spec.edges():
            if e.from_label in kept and e.to_label in kept and kept[e.from_label] and kept[e.to_label]:
                try:  # only the edges between drawn vertices, with their own cap
                    rows = ask(f"MATCH (a:{e.from_label})-[:{e.name}]->(b:{e.to_label}) "
                               f"WHERE a._key IN {cypher_list(kept[e.from_label])} "
                               f"AND b._key IN {cypher_list(kept[e.to_label])} RETURN a._key, b._key LIMIT {MAX_EDGES + 1}",
                               ["a", "b"])
                except ToolError:
                    continue  # an endpoint label is denied: so is the edge
                if len(rows) > MAX_EDGES:
                    truncated.append(e.name)
                    rows = rows[:MAX_EDGES]
                edges += [{"label": e.name, "from": [e.from_label, str(r["a"])], "to": [e.to_label, str(r["b"])]}
                          for r in rows]
        return {"labels": names, "vertices": vertices, "edges": edges, "denied": denied, "truncated": truncated}

    def _graph_sql(self, spec: Spec, labels: list[str], run: dict[str, Any]) -> dict[str, Any]:
        """_graph for the postgres store, which has no Cypher."""
        def ask(sql: str) -> list[dict[str, Any]]:
            return self.tools.sql(sql, run["as_of"], MAX_EDGES + 1, role=run["role"], known_at=run["known_at"])["rows"]

        names = [l for l in labels if l in spec.labels and not spec.labels[l].is_edge]
        vertices, edges, denied, truncated = [], [], [], []
        kept: dict[str, str] = {}
        for name in names:
            try:
                rows = ask(f"SELECT properties AS p FROM {qi(name)} ORDER BY properties->>'_key' LIMIT {MAX_DRAW + 1}")
            except ToolError as e:
                denied.append({"label": name, "reason": str(e)})
                continue
            if len(rows) > MAX_DRAW:
                truncated.append(name)
                rows = rows[:MAX_DRAW]
            vertices += [_drawn(spec.labels[name], r["p"]) for r in rows]
            kept[name] = ", ".join(ql(str(r["p"].get("_key"))) for r in rows)
        for e in spec.edges():
            if kept.get(e.from_label) and kept.get(e.to_label):
                try:
                    rows = ask(f"SELECT a.properties->>'_key' AS a, b.properties->>'_key' AS b FROM {qi(e.name)} e "
                               f"JOIN {qi(e.from_label)} a ON a.id = e.start_id JOIN {qi(e.to_label)} b ON b.id = e.end_id "
                               f"WHERE a.properties->>'_key' IN ({kept[e.from_label]}) "
                               f"AND b.properties->>'_key' IN ({kept[e.to_label]}) LIMIT {MAX_EDGES + 1}")
                except ToolError:
                    continue
                if len(rows) > MAX_EDGES:
                    truncated.append(e.name)
                    rows = rows[:MAX_EDGES]
                edges += [{"label": e.name, "from": [e.from_label, r["a"]], "to": [e.to_label, r["b"]]} for r in rows]
        return {"labels": names, "vertices": vertices, "edges": edges, "denied": denied, "truncated": truncated}

    def scenarios(self) -> dict[str, Any]:
        if self._scenarios is not None:
            return {"source": "file", "scenarios": self._scenarios}
        return {"source": "derived", "scenarios": self._derived()}

    def _derived(self) -> list[dict[str, Any]]:
        """Scenarios from the applied spec and the load log, for a graph without a scenarios file."""
        with db.connect(self.dsn) as conn:
            spec = self._spec(conn)
            try:
                loads = conn.execute("SELECT as_of, loaded_at FROM governed_ontology.load_log "
                                     "WHERE graph = %s ORDER BY as_of", (self.graph,)).fetchall()
            except psycopg.Error:
                loads = []
        if spec is None:
            return []
        # a plain reader's spec has no reader lists: the roles it can act as, as Data.roles offers
        readers = self.roles()
        count = "MATCH (n) RETURN labels(n), count(*)"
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


def _drawn(label: Any, p: Any) -> dict[str, Any]:
    """A vertex as the page draws it."""
    p = p if isinstance(p, dict) else {}
    shown = {k: v for k, v in p.items() if not k.startswith("_")}
    acl = label.row_acl
    return {"label": label.name, "key": str(p.get("_key")),
            "text": str(shown.get("name") or shown.get("title") or (f"#{shown['id']}" if "id" in shown else p.get("_key"))),
            "group": None if acl is None else (p.get("_acl") or None) if acl.from_edge else shown.get(acl.column),
            "properties": shown}


def page() -> bytes:
    return resources.files("governed_ontology").joinpath("dashboard.html").read_bytes()


def export(dsn: str, graph: str, out: str, scenarios: str | None = None, max_age: str | None = None) -> list[str]:
    """Write the page and every answer it asks for into OUT, for a static host such as GitHub Pages.

    The answers are fixed: the page reads data/<name>.json instead of the API, hides View as,
    As of and Query, and shows each scenario as it was when exported.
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
    for role in roles or [None]:
        suffix = f"-{role}" if role else ""
        try:
            line = data.timeline(role, STATIC_INSTANTS)
            graphs = [data.graph_at(role, at) for at in dict.fromkeys(e["as_of"] for e in line["events"])]
        except DashboardError as e:  # no past instants (memgraph), or a role that may open none
            graphs = []
            line = {"events": [], "more": False, "note": str(e)}
        files[f"timeline{suffix}"] = line
        for i, g in enumerate(graphs):
            files[f"graph{suffix}-{i}"] = g
        # the page offers these pairs, older first; approvals and applies change no row
        pairs = list(dict.fromkeys(e["as_of"] for e in line["events"] if e["kind"] in ("load", "tag")))[:STATIC_COMPARED]
        for j, b in enumerate(pairs):
            for i, a in enumerate(pairs[j + 1:], j + 1):
                files[f"changes{suffix}-{i}-{j}"] = data.changes(a, b, role)
    files["static"] = {"roles": roles or []}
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
    html = page().decode()
    assert '<html lang="en">' in html
    (root / "index.html").write_text(html.replace('<html lang="en">', '<html lang="en" data-static="1">', 1), encoding="utf-8")
    return ["index.html", *(f"data/{n}.json" for n in files)]


LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


def check_allowed_host(value: str) -> str:
    """A loopback HOST:PORT the browser may use, e.g. a port-forward on another local port."""
    host, _, port = value.rpartition(":")
    if host not in LOOPBACK_NAMES or not port.isdigit() or not 0 < int(port) < 65536:
        raise ValueError(f"--allowed-host {value!r}: give a loopback HOST:PORT "
                         f"({', '.join(LOOPBACK_NAMES)} with a port), such as localhost:9000")
    return f"{host}:{int(port)}"


def make_handler(data: Data, port: int, extra_hosts: tuple[str, ...] = ()):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}", *(check_allowed_host(h) for h in extra_hosts)}
    # a browser drops the default port 80 from Host, so localhost:80 also arrives as plain localhost
    allowed_hosts |= {h.rsplit(":", 1)[0] for h in allowed_hosts if h.endswith(":80")}

    class Handler(BaseHTTPRequestHandler):
        server_version = "governed-ontology"

        def log_message(self, fmt, *args):  # quiet
            pass

        def _send(self, code: int, body: bytes, ctype: str) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
                             "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, code: int, obj: Any) -> None:
            self._send(code, json.dumps(obj, ensure_ascii=False, default=str).encode(), "application/json")

        def _guard(self, api: bool) -> bool:
            if self.headers.get("Host") not in allowed_hosts:
                self._send(403, b"forbidden host", "text/plain")
                return False
            if api and self.headers.get(HEADER) != "1":
                self._send(403, b"missing header", "text/plain")
                return False
            return True

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/":
                if self._guard(api=False):
                    self._send(200, page(), "text/html; charset=utf-8")
                return
            if not self._guard(api=True):
                return
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/api/overview":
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
                    out = data.graph_at(q.get("role"), q.get("as_of"), labels)
                elif u.path == "/api/scenarios":
                    out = data.scenarios()
                else:
                    self._json(404, {"error": "not found"})
                    return
                self._json(200, out)
            except (DashboardError, KeyError, ValueError) as e:
                self._json(400, {"error": str(e)})
            except Exception as e:  # a store or driver error: say why, instead of closing the connection
                self._json(502, {"error": f"the graph cannot be read: {runs.error_text(e)}"})

        def do_POST(self):
            if not self._guard(api=True):
                return
            path = urlparse(self.path).path
            if path not in ("/api/query", "/api/compare"):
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
                self._json(502, {"error": f"the graph cannot be read: {runs.error_text(e)}"})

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
