"""A local, read-only dashboard for a governed graph.

``governed-ontology dashboard --graph G`` serves one page on 127.0.0.1. Every
number on it comes from the database as a role sees it:

* the login role by default;
* another role when the viewer picks one, through ``SET LOCAL ROLE``, which
  PostgreSQL allows only when the login is a member of that role.

Nothing on the page writes. The server answers only requests addressed to the
loopback host and JSON requests carrying its own header, so another site open in
the same browser cannot read or drive it.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Any
from urllib.parse import parse_qs, urlparse

import psycopg

from . import audit as audit_mod
from . import db, governance
from .mcp_server import Tools, ToolError, _json
from .policy import qi
from .spec import SpecError, Spec, diff as spec_diff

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
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def _role(value: str | None) -> str | None:
    if value and not _IDENT.match(value):
        raise DashboardError("role must be a plain identifier")
    return value or None


class Data:
    """What the page shows. Each method opens its own short connection."""

    def __init__(self, dsn: str, graph: str):
        self.dsn, self.graph = dsn, graph
        self.tools = Tools(dsn, graph)

    def _spec(self, conn) -> Spec | None:
        try:
            return governance.readable_spec(conn, self.graph)
        except (governance.GovernanceError, psycopg.Error, SpecError):
            return None

    def _count(self, conn, label: str, edge: bool, role: str | None, at: datetime | None) -> int | None:
        """Rows of a label visible to the role at the time; None when the role may not read it."""
        pattern = f"()-[n:{label}]->()" if edge else f"(n:{label})"
        try:
            with conn.transaction():
                conn.execute("SET TRANSACTION READ ONLY")
                if role:
                    conn.execute(f"SET LOCAL ROLE {qi(role)}")
                if at:
                    conn.execute("SELECT set_config('governed_ontology.as_of', %s, true)", (at.isoformat(),))
                row = db.cypher(conn, self.graph, f"MATCH {pattern} RETURN count(n)", ["c"])
        except psycopg.errors.InsufficientPrivilege:
            return None
        return int(str(row[0][0])) if row else 0

    def overview(self, role: str | None = None, as_of: str | None = None) -> dict[str, Any]:
        role, at = _role(role), _ts(as_of)
        who = self.tools.whoami()
        with db.connect(self.dsn) as conn:
            spec = self._spec(conn)
            bypass, = conn.execute(
                "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = %s", (role or who["user"],)).fetchone()
            try:
                last = conn.execute(
                    "SELECT as_of, loaded_at, loaded_by, ontology_version FROM governed_ontology.load_log "
                    "WHERE graph = %s ORDER BY as_of DESC LIMIT 1", (self.graph,)).fetchone()
            except psycopg.Error:
                last = None
            labels = []
            for l in (spec.labels.values() if spec else []):
                labels.append({
                    "label": l.name, "kind": "edge" if l.is_edge else "vertex", "table": l.table,
                    "readers": l.readers, "row_acl": l.row_acl.column if l.row_acl else None,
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
                    for res in audit_mod.run(conn, spec, [r for r in roles], at):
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

    def query(self, cypher: str, as_of: str | None, role: str | None, columns: list[str] | None) -> dict[str, Any]:
        try:
            return self.tools.query(cypher, columns, as_of or None, 200, role=_role(role))
        except ToolError as e:
            raise DashboardError(str(e)) from e


def page() -> bytes:
    return resources.files("governed_ontology").joinpath("dashboard.html").read_bytes()


def make_handler(data: Data, port: int):
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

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
                else:
                    self._json(404, {"error": "not found"})
                    return
                self._json(200, out)
            except (DashboardError, KeyError, ValueError) as e:
                self._json(400, {"error": str(e)})

        def do_POST(self):
            if not self._guard(api=True):
                return
            if urlparse(self.path).path != "/api/query":
                self._json(404, {"error": "not found"})
                return
            try:
                n = min(int(self.headers.get("Content-Length", 0)), 100_000)
                body = json.loads(self.rfile.read(n) or b"{}")
                cols = [c.strip() for c in (body.get("columns") or "").split(",") if c.strip()] or None
                self._json(200, data.query(body.get("cypher", ""), body.get("as_of"), body.get("role"), cols))
            except (DashboardError, ValueError) as e:
                self._json(400, {"error": str(e)})

    return Handler


def serve(dsn: str, graph: str, port: int = 8765) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), BaseHTTPRequestHandler)
    # build the handler after binding, so port 0 (any free port) gets the right Host check
    server.RequestHandlerClass = make_handler(Data(dsn, graph), server.server_address[1])
    return server
