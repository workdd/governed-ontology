"""MCP server: let an agent read a governed graph as its own database role.

The server connects with the DSN it is given and never changes role, so the
database decides what the agent sees: label grants, row-level security, row
ACLs and the valid-time window apply exactly as they do for a person using psql.

Over HTTP (``mcp --http``) one server serves many people: each bearer token
names a database role, and every tool call runs on a fresh connection after
``SET ROLE`` to it. The login itself must be NOINHERIT, so it holds no grant of
its own, and text that could switch role inside a statement is refused.

Tools are read-only. ``propose`` is offered only when the operator turns it on,
and there is no approve or apply tool: an agent that could approve its own
proposals would make the review meaningless.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Any

import psycopg

from . import backend, db, governance, instants
from .spec import Meaning, Spec, SpecError, _label_from_dict
from .spec import diff as spec_diff
from .sqltext import qi

# Cypher clauses that write. The transaction is READ ONLY as well; this check
# gives a clear message before the query reaches the database.
_WRITE = re.compile(r"\b(CREATE|MERGE|SET|DELETE|DETACH|REMOVE)\b", re.IGNORECASE)
_SUFFIX = re.compile(r"::(vertex|edge|path)\b")
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# A statement that calls set_config('role', ...) would run the rest of itself as another role the
# login may switch to; U& escapes could spell the name without these letters.
_ROLE_SWITCH = re.compile(r"set_config|u&", re.IGNORECASE)
# Functions that answer for a role given by name. The database checks who asks; one whose functions are older than
# 0.18.1 checks the login, which on a shared server may act as every caller.
_ASKS_FOR = re.compile(r"(label_shapes|terms|definitions|timeline|thinned|tag|propose_meaning)_for\b|blocked_then", re.IGNORECASE)
_TOKEN_LINE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)\s+([0-9a-f]{64})$")


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class TokenFile:
    """Lines of `role sha256(token)`; # starts a comment. Re-read when the file changes, so removing
    a line refuses that token without a restart. Tokens themselves are never stored."""

    def __init__(self, path: str):
        self.path = path
        self._mtime: float | None = None
        self._by_hash: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        mtime = os.stat(self.path).st_mtime
        if mtime == self._mtime:
            return
        by_hash: dict[str, str] = {}
        with open(self.path, encoding="utf-8") as f:
            for n, raw in enumerate(f, 1):
                line = raw.split("#", 1)[0].strip()
                if not line:
                    continue
                m = _TOKEN_LINE.match(line)
                if not m:
                    raise ValueError(f"{self.path} line {n}: expected `role sha256-hex`")
                by_hash[m.group(2)] = m.group(1)
        self._by_hash, self._mtime = by_hash, mtime

    def roles(self) -> list[str]:
        self._load()
        return sorted(set(self._by_hash.values()))

    def role_for(self, token: str) -> str | None:
        if not token:
            return None
        return self.role_of_hash(token_hash(token))

    def role_of_hash(self, h: str) -> str | None:
        """The role of a token by its hash, or None once its line is gone."""
        self._load()
        found = None
        for known, role in self._by_hash.items():  # compare every entry, in constant time each
            if hmac.compare_digest(known, h):
                found = role
        return found


def check_http_login(conn: psycopg.Connection, roles: list[str]) -> None:
    """Refuse a login that could read on its own, or that cannot switch to every role in the token file."""
    user, sup, bypass, inherit = conn.execute(
        "SELECT rolname, rolsuper, rolbypassrls, rolinherit FROM pg_roles WHERE rolname = current_user").fetchone()
    if sup or bypass:
        raise ValueError(f"login {user} is a superuser or has BYPASSRLS: it would see every row; "
                         "serve HTTP with a login that holds nothing itself")
    if inherit:
        raise ValueError(f"login {user} inherits its roles' grants; make it NOINHERIT "
                         f"(ALTER ROLE {user} NOINHERIT) so it reads only after switching to a token's role")
    for r in roles:
        row = conn.execute("SELECT rolsuper OR rolbypassrls, pg_has_role(current_user, oid, 'SET') "
                           "FROM pg_roles WHERE rolname = %s", (r,)).fetchone()
        if row is None or not row[1]:
            raise ValueError(f"login {user} cannot switch to role {r}: GRANT {r} TO {user}")
        if row[0]:
            raise ValueError(f"role {r} is a superuser or has BYPASSRLS; tokens must name reader roles")
        if not conn.execute("SELECT has_database_privilege(%s, current_database(), 'TEMPORARY')", (r,)).fetchone()[0]:
            raise ValueError(f"role {r} may not make temporary objects, which keep a caller's query in its role: "
                             f"GRANT TEMPORARY ON DATABASE {conn.info.dbname} TO {r}")
    if conn.execute("SELECT pg_is_in_recovery()").fetchone()[0]:
        raise ValueError("the database is a read-only replica, where a caller's query cannot be kept in its role: "
                         "give the primary's address")

MAX_ROWS = 1000


class Unreachable(psycopg.OperationalError):
    """The database did not accept a connection, with a message that says what to check.

    Still an OperationalError, so callers that handled a failed connection before keep doing so.
    """

    def __init__(self, error: psycopg.OperationalError):
        first = (str(error).strip().splitlines() or ["connection failed"])[0]
        super().__init__(f"cannot connect to the database: {first}. Check ONTOLOGY_DSN and that the server "
                         "is reachable; the tool was not run.")


# at startup, how long to wait for the database before serving the tools of every store
STARTUP_CONNECT_TIMEOUT = 5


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

    def __init__(self, dsn: str, graph: str, allow_propose: bool = False,
                 role_of: Callable[[], str | None] | None = None):
        """role_of, when given, names the role of the caller of each tool (over HTTP: the token's role)."""
        self.dsn, self.graph, self.allow_propose, self.role_of = dsn, graph, allow_propose, role_of
        self._store: str | None = None
        self.check: Callable[[psycopg.Connection], None] | None = None  # looks at each new connection before it is used

    @contextmanager
    def _connect(self, role: str | None = None, connect_timeout: int | None = None) -> Iterator[psycopg.Connection]:
        if self.role_of is not None and role is None:
            role = self.role_of()
            if role is None or not _IDENT.match(role):
                raise ToolError("no authenticated role for this request")
        try:
            conn = db.connect(self.dsn, connect_timeout=connect_timeout)
        except psycopg.OperationalError as e:
            raise Unreachable(e) from e
        with conn:
            if self.check is not None:
                self.check(conn)
            if role is not None:
                conn.execute(f"SET ROLE {qi(role)}")
            yield conn

    def _backend(self, conn: psycopg.Connection):
        """The graph's backend; on a shared server, one that runs a caller's text where the role cannot change."""
        b = backend.for_connection(conn, self.graph)
        b.sealed = self.role_of is not None
        return b

    def _refuse_role_switch(self, text: str) -> None:
        if self.role_of is not None and _ROLE_SWITCH.search(text):
            raise ToolError("set_config and U& escapes are refused on a shared server: they could switch role")
        if self.role_of is not None and _ASKS_FOR.search(text):
            raise ToolError("functions that answer for a named role are refused on a shared server")

    def store(self, connect_timeout: int | None = None) -> str:
        """The store the graph lives in: age (Cypher), postgres (SQL), neo4j or memgraph. Unreachable without a database."""
        if self._store is None:
            with self._connect(connect_timeout=connect_timeout) as conn:
                self._store = backend.for_connection(conn, self.graph).name
        return self._store

    def _times(self, conn: psycopg.Connection, as_of: str | None, known_at: str | None,
               role: str | None = None) -> tuple[str | None, dict[str, str]]:
        """as_of as an instant (it may name a tag), and a warning for the answer when prune thinned it."""
        if known_at is not None:
            try:
                datetime.fromisoformat(known_at)
            except ValueError as e:
                raise ToolError("known_at must be an ISO 8601 date or timestamp") from e
        try:
            as_of = instants.resolve(conn, self.graph, as_of, role)
            near = instants.thinned(conn, self.graph, as_of, known_at, role)
        except instants.InstantError as e:
            raise ToolError(str(e)) from e
        except psycopg.Error:  # a role this login cannot act as: the query itself says so
            near = None
        return as_of, {"warning": instants.warning(as_of or known_at, near)} if near is not None else {}

    def timeline(self, since: str | None = None, until: str | None = None, limit: int = 100,
                 role: str | None = None) -> dict[str, Any]:
        """The instants of the graph that as_of can read: loads, approvals and tags, newest first."""
        with self._connect() as conn:
            if backend.for_connection(conn, self.graph).name == "memgraph":
                raise ToolError("the memgraph store keeps the current graph only: there are no past instants")
            try:
                bounds = [instants.at(conn, self.graph, v, role) for v in (since, until)]
                return instants.timeline(conn, self.graph, *bounds, limit=max(1, min(int(limit), MAX_ROWS)), role=role)
            except instants.InstantError as e:
                raise ToolError(str(e)) from e

    def changes(self, from_instant: str, to_instant: str | None = None, label: str | None = None, limit: int = 200,
                role: str | None = None) -> dict[str, Any]:
        """Vertices and edges added, removed and changed between two instants, as the current role sees them."""
        from . import changes
        with self._connect(role) as conn:
            try:
                bounds = [instants.at(conn, self.graph, v) for v in (from_instant, to_instant)]
                return _json(changes.compare(conn, self.graph, *bounds, labels=[label] if label else None,
                                             limit=max(1, min(int(limit), MAX_ROWS))))
            except backend.PermissionDenied as e:
                raise ToolError(f"permission denied: {e}") from e
            except (instants.InstantError, backend.BackendError) as e:
                raise ToolError(str(e)) from e

    def _postgres(self, conn: psycopg.Connection) -> backend.PostgresBackend:
        b = self._backend(conn)
        if not isinstance(b, backend.PostgresBackend):
            raise ToolError(f"graph {self.graph} is in the {b.name} store: use query with Cypher")
        return b

    def sql(self, sql: str, as_of: str | None = None, max_rows: int = 200, role: str | None = None,
            known_at: str | None = None) -> dict[str, Any]:
        """Run one read-only SQL statement on a graph in the postgres store, as the current role."""
        self._refuse_role_switch(sql)
        if role is not None and not _IDENT.match(role):
            raise ToolError("role names must be plain identifiers")
        max_rows = max(1, min(int(max_rows), MAX_ROWS))
        with self._connect() as conn:
            as_of, warning = self._times(conn, as_of, known_at, role)
            try:
                cols, rows, more = self._postgres(conn).sql(sql, graph=self.graph, role=role, as_of=as_of,
                                                            known_at=known_at, max_rows=max_rows)
            except backend.PermissionDenied as e:
                raise ToolError(f"permission denied: {e}") from e
            except backend.QueryError as e:
                raise ToolError(str(e)) from e
        out = {"rows": [{c: _json(v) for c, v in zip(cols, r)} for r in rows], "truncated": more,
               "as_of": as_of or known_at or "now", **warning}
        if known_at is not None:
            out["known_at"] = known_at
        return out

    def neighbors(self, vertex_id: int, direction: str = "both", edge_label: str | None = None,
                  as_of: str | None = None, known_at: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        with self._connect() as conn:
            as_of, warning = self._times(conn, as_of, known_at)
            if warning:  # a list has no room for a warning, and must not look complete
                raise ToolError(warning["warning"])
            try:
                return _json(self._postgres(conn).neighbors(
                    int(vertex_id), graph=self.graph, direction=direction, edge_label=edge_label, as_of=as_of,
                    known_at=known_at, limit=max(1, min(int(limit), MAX_ROWS))))
            except backend.PermissionDenied as e:
                raise ToolError(f"permission denied: {e}") from e
            except backend.QueryError as e:
                raise ToolError(str(e)) from e

    def paths(self, start_id: int, end_id: int | None = None, max_hops: int = 3, direction: str = "out",
              as_of: str | None = None, known_at: str | None = None, limit: int = 100,
              max_expanded: int = backend.DEFAULT_PATH_BUDGET) -> dict[str, Any]:
        with self._connect() as conn:
            as_of, warning = self._times(conn, as_of, known_at)
            try:
                return warning | _json(self._postgres(conn).paths(
                    int(start_id), graph=self.graph, end_id=None if end_id is None else int(end_id),
                    max_hops=max_hops, direction=direction, as_of=as_of, known_at=known_at,
                    limit=max(1, min(int(limit), MAX_ROWS)), max_expanded=int(max_expanded)))
            except backend.PermissionDenied as e:
                raise ToolError(f"permission denied: {e}") from e
            except backend.QueryError as e:
                raise ToolError(str(e)) from e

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
            rows = backend.for_connection(conn, self.graph).readable_labels(self.graph)
            try:
                # only the shapes of labels this role may read: a reader cannot read the spec itself
                shapes = {n: _label_from_dict(n, d) for n, d in governance.label_shapes(conn, self.graph).items()}
            except (governance.GovernanceError, psycopg.Error, SpecError):
                shapes = {}
        out = []
        for name, is_edge in rows:
            item: dict[str, Any] = {"label": name, "kind": "edge" if is_edge else "vertex"}
            l = shapes.get(name)
            if l is not None:
                item["properties"] = list(l.properties) or None
                if l.is_edge:
                    item["from"], item["to"] = l.from_label, l.to_label
                if l.row_acl:
                    item["row_acl"] = l.row_acl.describe()
                m = l.meaning
                if m:
                    item["description"] = m.description
                    item["synonyms"] = list(m.synonyms) or None
                    item["property_descriptions"] = dict(m.properties) or None
            out.append({k: v for k, v in item.items() if v is not None})
        return out

    def terms(self) -> list[dict[str, Any]]:
        """Business terms whose labels the current role may all read, from the applied spec."""
        with self._connect() as conn:
            try:
                found = governance.terms(conn, self.graph)
            except governance.GovernanceError as e:
                raise ToolError(str(e)) from e
        out = []
        for key in sorted(found):
            t = found[key]
            item = {"term": key, "name": t.get("name"), "definition": t.get("definition"), "expr": t.get("expr"),
                    "labels": t.get("labels"), "synonyms": t.get("synonyms")}
            out.append({k: v for k, v in item.items() if v})
        return out

    def definitions(self) -> dict[str, Any]:
        """Approved rules and metrics on labels the current role may read."""
        with self._connect() as conn:
            try:
                return governance.definitions(conn, self.graph)
            except governance.GovernanceError as e:
                raise ToolError(str(e)) from e

    def metric(self, name: str, as_of: str | None = None, since: str | None = None, until: str | None = None,
               known_at: str | None = None) -> dict[str, Any]:
        """Compute an approved metric as the current role, per group."""
        from . import metrics
        for what, v in (("since", since), ("until", until)):
            if v is not None:
                try:
                    datetime.fromisoformat(v)
                except ValueError as e:
                    raise ToolError(f"{what} must be an ISO 8601 date or timestamp") from e
        with self._connect() as conn:
            as_of, warning = self._times(conn, as_of, known_at)
            try:
                return warning | _json(metrics.evaluate(conn, self.graph, name, as_of=as_of, known_at=known_at,
                                              since=since, until=until))
            except (metrics.MetricError, governance.GovernanceError) as e:
                raise ToolError(str(e)) from e

    def query(self, cypher: str, columns: list[str] | None = None, as_of: str | None = None,
              max_rows: int = 200, role: str | None = None, known_at: str | None = None) -> dict[str, Any]:
        """Run a read-only Cypher query as the current role.

        role is for the dashboard's "view as": SET LOCAL ROLE, which PostgreSQL
        allows only for roles the login belongs to. The MCP tool never passes it.
        """
        self._refuse_role_switch(cypher)
        if _WRITE.search(_strip_comments(cypher)):
            raise ToolError("only read queries are allowed (no CREATE, MERGE, SET, DELETE or REMOVE)")
        columns = columns or ["result"]
        if not all(_IDENT.match(c) for c in columns) or (role is not None and not _IDENT.match(role)):
            raise ToolError("column and role names must be plain identifiers")
        max_rows = max(1, min(int(max_rows), MAX_ROWS))
        with self._connect() as conn:
            as_of, warning = self._times(conn, as_of, known_at, role)
            try:
                rows = self._backend(conn).query(cypher, columns, graph=self.graph, role=role,
                                                          as_of=as_of, known_at=known_at)
            except backend.PermissionDenied as e:
                raise ToolError(f"permission denied: {e}") from e
            except backend.QueryError as e:
                raise ToolError(str(e)) from e
        data = [{c: _agtype(v) for c, v in zip(columns, r)} for r in rows[:max_rows]]
        out = {"rows": data, "truncated": len(rows) > max_rows, "as_of": as_of or known_at or "now", **warning}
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

    def missing_descriptions(self) -> dict[str, Any]:
        """The labels the current role may read whose description, or a property's, is empty."""
        from .describe import missing
        with self._connect() as conn:
            try:
                shapes = {n: _label_from_dict(n, d) for n, d in governance.label_shapes(conn, self.graph).items()}
                waiting = governance.awaiting(conn, self.graph)
            except (governance.GovernanceError, SpecError) as e:
                raise ToolError(str(e)) from e
        out = []
        for name, l in sorted(shapes.items()):
            lacks = missing(l)
            if lacks:
                item = {"label": name, "kind": l.kind, "from": l.from_label, "to": l.to_label,
                        "description": l.meaning.description if l.meaning else None, "missing": lacks}
                out.append({k: v for k, v in item.items() if v is not None})
        return {"labels": out} | ({"awaiting_approval": waiting} if waiting is not None else {})

    def propose_descriptions(self, labels: list[dict[str, Any]]) -> str:
        """Propose text for empty slots of labels the current role may read, as a version for review."""
        if not self.allow_propose:
            raise ToolError("propose is turned off; start the server with --allow-propose")
        meaning: dict[str, dict] = {}
        for item in labels:
            name = str(item.get("label") or "")
            if not name or name in meaning:
                raise ToolError("give each label once, as {label, description, synonyms, properties}")
            try:
                meaning[name] = Meaning.from_dict(name, {k: v for k, v in item.items() if k != "label" and v}).to_dict()
            except SpecError as e:
                raise ToolError(str(e)) from e
            if "by" in meaning[name]:
                raise ToolError(f"{name}: the server records who proposed the text")
        with self._connect() as conn:
            try:
                v = governance.propose_meaning(conn, self.graph, meaning)
            except governance.GovernanceError as e:
                raise ToolError(str(e)) from e
        return (f"proposed {self.graph} v{v}. Nothing has changed yet: an approver reviews it and runs "
                f"`governed-ontology ontology approve --graph {self.graph} --version {v}`, then "
                f"`governed-ontology apply --graph {self.graph}` and "
                f"`governed-ontology load --graph {self.graph} --source SOURCE_DSN`. "
                "Between those two, `status` calls the graph stale")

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
        return (f"proposed {s.graph} v{s.version}; a member of the approver roles must approve it, "
                "then it is applied and the graph loaded again")


FILL_IN = """Fill in the missing descriptions of the graph {graph}.

1. Call missing_descriptions. If it is empty, say so and stop. If a version is awaiting approval, tell me and stop.
2. Look at a few rows of each label with the query or sql tool, to see what its values mean.
3. Write one plain sentence per label (what one row stands for) and a short phrase per property (what the value means,
   not its type). Leave out what the names and values do not show; do not guess.
   Do not name other labels or tables in a label's text, except an edge's two ends. Quote no value that names a person.
4. Show me the text. When I agree, send it all in one propose_descriptions call.
5. Tell me the version number and the approve, apply and load commands it returns. Do not run them yourself."""


def build(dsn: str, graph: str, allow_propose: bool = False, tokens: TokenFile | None = None,
          public_url: str | None = None):
    try:
        from mcp.server.mcpserver import MCPServer
        from mcp.server.mcpserver.exceptions import ToolError as McpToolError
        from mcp.types import ToolAnnotations
    except ImportError as e:  # pragma: no cover - depends on the optional extra
        raise RuntimeError("install the mcp extra: pip install 'governed-ontology[mcp]'") from e

    auth: dict[str, Any] = {}
    if tokens is not None:
        from mcp.server.auth.middleware.auth_context import get_access_token
        from mcp.server.auth.provider import AccessToken
        from mcp.server.auth.settings import AuthSettings

        class Verifier:
            async def verify_token(self, token: str) -> AccessToken | None:
                role = tokens.role_for(token)
                return None if role is None else AccessToken(token=token, client_id=role, subject=role, scopes=[])

        def role_of() -> str | None:
            tok = get_access_token()
            return tok.client_id if tok else None

        url = (public_url or "http://127.0.0.1:8000").rstrip("/")
        auth = {"token_verifier": Verifier(),
                "auth": AuthSettings(issuer_url=url, resource_server_url=f"{url}/mcp",
                                     validate_token_resource=False)}  # opaque tokens this server alone issues
        t = Tools(dsn, graph, allow_propose, role_of=role_of)
        roles = tokens.roles()
        if not roles:
            raise RuntimeError(f"{tokens.path} has no tokens: add one with `governed-ontology mcp-token`")
        with t._connect(roles[0]) as conn:  # the store is the same for every role; ask as one of them
            t._store = backend.for_connection(conn, graph).name
        store = t._store
    else:
        t = Tools(dsn, graph, allow_propose)
        try:
            store = t.store(connect_timeout=STARTUP_CONNECT_TIMEOUT)
        except Unreachable as e:
            # start anyway so a client can list the tools; each call connects again and reports the error
            print(f"governed-ontology mcp: {e} Serving the tools of every store until it answers.", file=sys.stderr)
            store = None
    if store == "postgres":
        intro = (f"Read the graph '{graph}', kept in plain PostgreSQL tables, as the database role this server "
                 "logs in with. Each label is a table in the graph's schema with id and properties (jsonb); "
                 "edge tables add start_id and end_id. _vertex and _edge hold every vertex and edge. ")
    elif store == "neo4j":
        intro = (f"Read the Neo4j graph '{graph}' as the database role this server logs in with. A query with "
                 "as_of or known_at reads a copy of the graph at that instant, built on first use (a few seconds). ")
    elif store == "memgraph":
        intro = (f"Read the Memgraph graph '{graph}' as the database role this server logs in with. It holds the "
                 "current graph only: as_of and known_at are refused. Procedure calls (CALL) are refused. ")
    elif store is None:
        intro = (f"Read the graph '{graph}' as the database role this server logs in with. The database did not "
                 "answer when this server started, so the tools of every store are listed: query takes Cypher "
                 "(Apache AGE, Neo4j, Memgraph), sql, neighbors and paths take the plain PostgreSQL store. A tool that does "
                 "not fit the graph's store says so. ")
    else:
        intro = f"Read the Apache AGE graph '{graph}' as the database role this server logs in with. "
    who = "the token's database role" if tokens is not None else "the database role this server logs in with"
    intro = intro.replace("the database role this server logs in with", who)
    server = MCPServer(
        "governed-ontology", **auth,
        instructions=(
            intro +
            "Rows the role may not see are filtered by the database, so an empty result can mean "
            "'not visible' as well as 'absent'. Start with labels to see what is readable and what it means, "
            "and terms for business terms and metrics defined on it. "
            + ("" if store == "memgraph" else "Use as_of (an ISO date, or a tag) to read the graph as it was then; "
               "timeline lists the instants there are.")
            + (" When asked to fill in descriptions, use missing_descriptions and propose_descriptions."
               if allow_propose else "")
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
                except (ToolError, Unreachable) as e:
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
    def terms() -> list[dict[str, Any]]:
        """Business terms and metrics: name, definition, an expression to adapt (never run by the server),
        and the labels it reads. Only terms whose labels you can all read are listed."""
        return t.terms()

    if store in ("postgres", None):
        @tool()
        def sql(sql: str, as_of: str | None = None, max_rows: int = 200,
                known_at: str | None = None) -> dict[str, Any]:
            """Run one read-only SQL statement, e.g. SELECT properties->>'name' FROM "Customers".

            Label tables are on the search path; properties is jsonb (use ->> for text).
            as_of reads the graph as it was at that ISO date or timestamp; default now.
            known_at reads what the graph held at that moment, before any later load.
            Only SELECT, WITH, VALUES or TABLE; the transaction is read-only.
            """
            return t.sql(sql, as_of, max_rows, known_at=known_at)

        @tool()
        def neighbors(vertex_id: int, direction: str = "both", edge_label: str | None = None,
                      as_of: str | None = None, known_at: str | None = None,
                      limit: int = 200) -> list[dict[str, Any]]:
            """Edges at a vertex (direction out, in or both) and the vertex at the other end of each."""
            return t.neighbors(vertex_id, direction, edge_label, as_of, known_at, limit)

        @tool()
        def paths(start_id: int, end_id: int | None = None, max_hops: int = 3, direction: str = "out",
                  as_of: str | None = None, known_at: str | None = None, limit: int = 100,
                  max_expanded: int = 100_000) -> dict[str, Any]:
            """Paths from a vertex along visible edges, up to max_hops (1 to 4), optionally ending at end_id.

            The search walks at most max_expanded partial paths, shallowest first; when it stops early,
            incomplete is true and some paths may be missing: set end_id or lower max_hops.
            """
            return t.paths(start_id, end_id, max_hops, direction, as_of, known_at, limit, max_expanded)
    if store == "memgraph":
        @tool()
        def query(cypher: str, columns: list[str] | None = None, max_rows: int = 200) -> dict[str, Any]:
            """Run a read-only Cypher query on the current graph, e.g. MATCH (c:Customers) RETURN c.name.

            columns names each RETURN item in order (default one column, "result").
            This graph is in Memgraph and holds the current graph only: there is no as_of or known_at.
            Write clauses are refused and the session is read-only. CALL is refused.
            """
            return t.query(cypher, columns, None, max_rows)
    elif store != "postgres":  # age, neo4j, or not known yet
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
    def definitions() -> dict[str, Any]:
        """Approved business rules and metrics on labels this role can read: what counts as, say, paid revenue."""
        return t.definitions()

    @tool()
    def metric(name: str, as_of: str | None = None, since: str | None = None, until: str | None = None,
               known_at: str | None = None) -> dict[str, Any]:
        """Compute an approved metric (see definitions) over the rows this role may see, per group.

        since and until (ISO dates) bound the metric's time_field; as_of reads the graph as it was then.
        null_rows counts rows without the field, which the aggregate leaves out.
        """
        return t.metric(name, as_of, since, until, known_at)

    if store != "memgraph":
        @tool()
        def timeline(since: str | None = None, until: str | None = None, limit: int = 100) -> dict[str, Any]:
            """The instants of this graph that as_of can read again, newest first: each load, each approved and
            applied ontology version, and tags people gave to an instant.

            Pass an event's as_of, or a tag's name, as as_of to another tool. whole is false where cleanup
            deleted versions: rows are missing there. The graph changes only at loads.
            """
            return t.timeline(since, until, limit)

        @tool()
        def changes(from_instant: str, to_instant: str | None = None, label: str | None = None,
                    limit: int = 200) -> dict[str, Any]:
            """What changed in the graph between two instants: vertices and edges added, removed and changed.

            Each instant is an ISO date or timestamp, or a tag from timeline; to_instant defaults to now.
            labels has the counts per label and changes at most limit of the changes, with the old and new
            value of each changed property. Both sides are what you may see: a row that came into your reach
            is added. not_compared names labels you could not read at one of the two. For changes to the
            ontology itself, use diff.
            """
            return t.changes(from_instant, to_instant, label, limit)

    @tool()
    def versions() -> list[dict[str, Any]]:
        """Ontology versions with status, proposer, approvers and when each was applied.

        Lists only versions you proposed, approved or may approve. An empty list does not mean that there are none:
        for the versions applied to the graph, use timeline where it is offered.
        """
        return t.versions()

    @tool()
    def spec(version: int | None = None) -> str:
        """An ontology spec version as YAML; the applied version when none is given."""
        return t.spec(version)

    @tool()
    def diff(from_version: int, to_version: int) -> list[str]:
        """Changes between two spec versions; widened access and inferred relations are flagged."""
        return t.diff(from_version, to_version)

    @tool()
    def missing_descriptions() -> dict[str, Any]:
        """Labels you can read that have no description yet, and their properties without one.

        awaiting_approval, when present, is a version already proposed: ask before proposing another.
        """
        return t.missing_descriptions()

    if allow_propose:
        @server.prompt(title="Fill in the descriptions")
        def fill_in_descriptions() -> str:
            """Write what the labels and properties of this graph mean, and propose it for review."""
            return FILL_IN.format(graph=graph)

        @tool(ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
        def propose_descriptions(labels: list[dict[str, Any]]) -> str:
            """Propose descriptions for labels you can read, as a new ontology version that waits for approval.

            Each item: {"label": "Orders", "description": "One sentence.", "synonyms": ["purchase"],
            "properties": {"status": "How far the order has got"}}; leave out what you do not know. Only empty
            slots are filled, so approved text is never replaced. Every reader of a label gets its text: do not
            name other labels or their tables in it, except an edge's two ends. Send all labels in one call.
            """
            return t.propose_descriptions(labels)

        @tool(ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False))
        def propose(spec_yaml: str) -> str:
            """Submit a spec version for review. It takes effect only after another role approves it."""
            return t.propose(spec_yaml)

    return server
