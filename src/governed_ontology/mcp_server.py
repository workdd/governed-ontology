"""MCP server: let an agent read a governed graph as its own database role.

The server connects with the DSN it is given and never changes role, so the
database decides what the agent sees: label grants, row-level security, row
ACLs and the valid-time window apply exactly as they do for a person using psql.

Tools are read-only. ``propose`` is offered only when the operator turns it on,
and there is no approve or apply tool: an agent that could approve its own
proposals would make the review meaningless.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from typing import Any

import psycopg

from . import db, governance
from .policy import qi
from .spec import Spec, SpecError, _label_from_dict, diff as spec_diff

# Cypher clauses that write. The transaction is READ ONLY as well; this check
# gives a clear message before the query reaches the database.
_WRITE = re.compile(r"\b(CREATE|MERGE|SET|DELETE|DETACH|REMOVE)\b", re.IGNORECASE)
_SUFFIX = re.compile(r"::(vertex|edge|path)\b")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

MAX_ROWS = 1000


class ToolError(ValueError):
    """A problem the agent can fix by changing its call."""


def _json(v: Any) -> Any:
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [_json(x) for x in v]
    if isinstance(v, dict):
        return {k: _json(x) for k, x in v.items()}
    return v


def _agtype(value: Any) -> Any:
    """agtype text to JSON: vertices, edges and paths lose their ::type suffix."""
    if value is None:
        return None
    text = _SUFFIX.sub("", str(value))
    try:
        return json.loads(text)
    except ValueError:
        return text


def _strip_comments(query: str) -> str:
    query = re.sub(r"/\*.*?\*/", " ", query, flags=re.S)
    query = re.sub(r"//[^\n]*", " ", query)
    return re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"", "''", query)


class Tools:
    """The tool bodies, separate from MCP so they can be tested directly."""

    def __init__(self, dsn: str, graph: str, allow_propose: bool = False):
        self.dsn, self.graph, self.allow_propose = dsn, graph, allow_propose

    def _connect(self) -> psycopg.Connection:
        return db.connect(self.dsn)

    def whoami(self) -> dict[str, Any]:
        with self._connect() as conn:
            user, = conn.execute("SELECT current_user").fetchone()
            roles = [r for r, in conn.execute(
                "SELECT rolname FROM pg_roles WHERE pg_has_role(current_user, oid, 'MEMBER') "
                "AND rolname <> current_user AND rolname NOT LIKE 'pg\\_%' ORDER BY 1")]
        return {"user": user, "member_of": roles, "graph": self.graph, "can_propose": self.allow_propose}

    def labels(self) -> list[dict[str, Any]]:
        """Labels of the graph that the current role may read, with their shape from the applied spec."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT l.name, l.kind FROM ag_catalog.ag_label l JOIN ag_catalog.ag_graph g ON g.graphid = l.graph "
                "WHERE g.name = %s AND l.name NOT LIKE '\\_ag\\_label\\_%%' "
                "AND has_table_privilege(l.relation, 'SELECT') ORDER BY l.kind DESC, l.name",
                (self.graph,),
            ).fetchall()
            try:
                # only the shapes of labels this role may read: a reader cannot read the spec itself
                shapes = {n: _label_from_dict(n, d) for n, d in governance.label_shapes(conn, self.graph).items()}
            except (governance.GovernanceError, psycopg.Error, SpecError):
                shapes = {}
        out = []
        for name, kind in rows:
            item: dict[str, Any] = {"label": name, "kind": "edge" if kind == "e" else "vertex"}
            l = shapes.get(name)
            if l is not None:
                item["properties"] = list(l.properties) or None
                if l.is_edge:
                    item["from"], item["to"] = l.from_label, l.to_label
                if l.row_acl:
                    item["row_acl"] = l.row_acl.column
            out.append({k: v for k, v in item.items() if v is not None})
        return out

    def query(self, cypher: str, columns: list[str] | None = None, as_of: str | None = None,
              max_rows: int = 200, role: str | None = None, known_at: str | None = None) -> dict[str, Any]:
        """Run a read-only Cypher query as the current role.

        role is for the dashboard's "view as": SET LOCAL ROLE, which PostgreSQL
        allows only for roles the login belongs to. The MCP tool never passes it.
        """
        if _WRITE.search(_strip_comments(cypher)):
            raise ToolError("only read queries are allowed (no CREATE, MERGE, SET, DELETE or REMOVE)")
        columns = columns or ["result"]
        if not all(_IDENT.match(c) for c in columns) or (role is not None and not _IDENT.match(role)):
            raise ToolError("column and role names must be plain identifiers")
        for name, v in (("as_of", as_of), ("known_at", known_at)):
            if v is not None:
                try:
                    datetime.fromisoformat(v)
                except ValueError as e:
                    raise ToolError(f"{name} must be an ISO 8601 date or timestamp") from e
        max_rows = max(1, min(int(max_rows), MAX_ROWS))
        with self._connect() as conn:
            try:
                with conn.transaction():
                    conn.execute("SET TRANSACTION READ ONLY")
                    if role is not None:
                        conn.execute(f"SET LOCAL ROLE {qi(role)}")
                    if as_of is not None:
                        conn.execute("SELECT set_config('governed_ontology.as_of', %s, true)", (as_of,))
                    if known_at is not None:
                        conn.execute("SELECT set_config('governed_ontology.known_at', %s, true)", (known_at,))
                    rows = db.cypher(conn, self.graph, cypher, columns)
            except psycopg.errors.InsufficientPrivilege as e:
                raise ToolError(f"permission denied: {e.diag.message_primary}") from e
            except psycopg.errors.InvalidParameterValue as e:
                raise ToolError(e.diag.message_primary or str(e)) from e
            except (psycopg.errors.SyntaxError, psycopg.errors.InvalidParameterValue,
                    psycopg.errors.DatatypeMismatch, psycopg.errors.UndefinedObject,
                    psycopg.errors.ReadOnlySqlTransaction, psycopg.errors.FeatureNotSupported) as e:
                raise ToolError(e.diag.message_primary or str(e)) from e
            except ValueError as e:
                raise ToolError(str(e)) from e
        data = [{c: _agtype(v) for c, v in zip(columns, r)} for r in rows[:max_rows]]
        out = {"rows": data, "truncated": len(rows) > max_rows, "as_of": as_of or known_at or "now"}
        if known_at is not None:
            out["known_at"] = known_at
        return out

    def versions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            return _json(governance.versions(conn, self.graph))

    def spec(self, version: int | None = None) -> str:
        """A spec version as YAML; the applied one by default."""
        with self._connect() as conn:
            try:
                s = governance.get_spec(conn, self.graph, version) if version else governance.applied_spec(conn, self.graph)
            except governance.GovernanceError as e:
                raise ToolError(str(e)) from e
        return s.to_yaml()

    def diff(self, from_version: int, to_version: int) -> list[str]:
        with self._connect() as conn:
            try:
                a = governance.get_spec(conn, self.graph, from_version)
                b = governance.get_spec(conn, self.graph, to_version)
            except governance.GovernanceError as e:
                raise ToolError(str(e)) from e
        return [str(c) for c in spec_diff(a, b)] or ["no changes"]

    def propose(self, spec_yaml: str) -> str:
        if not self.allow_propose:
            raise ToolError("propose is turned off; start the server with --allow-propose")
        try:
            s = Spec.from_yaml(spec_yaml)
        except (SpecError, ValueError) as e:
            raise ToolError(f"invalid spec: {e}") from e
        if s.graph != self.graph:
            raise ToolError(f"spec is for graph {s.graph}, this server serves {self.graph}")
        with self._connect() as conn:
            try:
                governance.propose(conn, s)
            except governance.GovernanceError as e:
                raise ToolError(str(e)) from e
            except psycopg.errors.InsufficientPrivilege as e:
                raise ToolError(f"permission denied: {e.diag.message_primary}") from e
        return f"proposed {s.graph} v{s.version}; a member of the approver roles must approve it"


def build(dsn: str, graph: str, allow_propose: bool = False):
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError as McpToolError
        from mcp.types import ToolAnnotations
    except ImportError as e:  # pragma: no cover - depends on the optional extra
        raise RuntimeError("install the mcp extra: pip install 'governed-ontology[mcp]'") from e

    t = Tools(dsn, graph, allow_propose)
    server = MCPServer(
        "governed-ontology",
        instructions=(
            f"Read the Apache AGE graph '{graph}' as the database role this server logs in with. "
            "Rows the role may not see are filtered by the database, so an empty result can mean "
            "'not visible' as well as 'absent'. Start with labels to see what is readable. "
            "Use as_of (ISO date) to read the graph as it was at that time."
        ),
    )
    read = ToolAnnotations(read_only_hint=True, open_world_hint=False)

    def tool(annotations=read):
        def wrap(fn):
            import functools

            @functools.wraps(fn)
            def inner(*a, **k):
                try:
                    return fn(*a, **k)
                except ToolError as e:
                    raise McpToolError(str(e)) from e
            return server.tool(annotations=annotations)(inner)
        return wrap

    @tool()
    def whoami() -> dict[str, Any]:
        """The database role this server acts as, the roles it is a member of, and the graph it serves."""
        return t.whoami()

    @tool()
    def labels() -> list[dict[str, Any]]:
        """Vertex and edge labels the current role can read, with properties and edge endpoints."""
        return t.labels()

    @tool()
    def query(cypher: str, columns: list[str] | None = None, as_of: str | None = None,
              max_rows: int = 200, known_at: str | None = None) -> dict[str, Any]:
        """Run a read-only Cypher query, e.g. MATCH (c:Customers) RETURN c.name.

        columns names each RETURN item in order (default one column, "result").
        as_of reads the graph as it was at that ISO date or timestamp; default now.
        known_at reads what the graph held at that moment, before any later load
        (for audits: what could this role see then); as_of defaults to it.
        Write clauses are refused and the transaction is read-only.
        """
        return t.query(cypher, columns, as_of, max_rows, known_at=known_at)

    @tool()
    def versions() -> list[dict[str, Any]]:
        """Ontology versions with status, proposer, approvers and when each was applied."""
        return t.versions()

    @tool()
    def spec(version: int | None = None) -> str:
        """An ontology spec version as YAML; the applied version when none is given."""
        return t.spec(version)

    @tool()
    def diff(from_version: int, to_version: int) -> list[str]:
        """Changes between two spec versions; widened access and inferred relations are flagged."""
        return t.diff(from_version, to_version)

    if allow_propose:
        @tool(ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
        def propose(spec_yaml: str) -> str:
            """Submit a spec version for review. It takes effect only after another role approves it."""
            return t.propose(spec_yaml)

    return server
