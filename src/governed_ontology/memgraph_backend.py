"""The memgraph store: the graph in Memgraph Enterprise, its governance in PostgreSQL.

It follows the neo4j store (``neo4j_backend``): the spec, its approval, the load log and role
membership stay in PostgreSQL; Memgraph speaks Bolt, so the same driver, loader, history model
(closed versions move to ``L__closed``) and impersonation apply. What differs:

* Access is label based only. Memgraph grants on labels, edge types and property names, never on
  a property's value, so a spec with a row ACL is refused (``Spec._validate_bolt``).
* Each PostgreSQL role that reads part of the graph gets one Memgraph user, ``go_<graph>__<role>``,
  holding its privileges directly (no Memgraph role): ``MATCH`` and nothing else among the clause
  privileges, ``READ`` on the nodes ``MATCHING EXACTLY`` each label it reads, ``READ`` on each edge
  type it reads, and ``READ`` on their properties. Only GRANT is written; a node or edge no rule
  matches is hidden by Memgraph's default deny, which is what hides the ``__closed`` versions.
* Memgraph runs a write sent in a read session when it is not in an explicit transaction (measured
  on 3.15.0), so every query runs in an explicit read transaction that is always rolled back, and
  procedure calls (``CALL``) are refused: a procedure may act outside the transaction, and whether
  Memgraph applies label privileges inside MAGE procedures is not verified.
* Memgraph Community has users but no privileges and no impersonation (each needs a licence key,
  measured on 3.15.0), so ``apply`` refuses it, as the neo4j store refuses Neo4j Community.

The privileges themselves could not be measured: the Enterprise licence needs a key, and its terms
forbid publishing evaluation results without Memgraph's written consent. So ``apply`` checks them on
the user's own instance before readers may use them: it probes the graph as every reader (labels,
unlabelled MATCH, every edge, variable-length paths, BFS) and, if any reader sees a node or edge the
spec does not give it, raises and leaves the new privileges unused (reads stay refused).
"""

from __future__ import annotations

import os
import re
import secrets
from typing import TYPE_CHECKING, Any

from .backend import BackendError, PermissionDenied, QueryError
from .neo4j_backend import CLOSED, MARKER, Neo4jBackend, principal

if TYPE_CHECKING:
    from .spec import Spec

ENV_URI = "GOVERNED_ONTOLOGY_MEMGRAPH_URI"
ENV_USER = "GOVERNED_ONTOLOGY_MEMGRAPH_USER"
ENV_PASSWORD = "GOVERNED_ONTOLOGY_MEMGRAPH_PASSWORD"
ENV_DATABASE = "GOVERNED_ONTOLOGY_MEMGRAPH_DATABASE"

COMMUNITY = ("Memgraph Community has no privileges or impersonation, so it cannot keep readers apart: "
             "the memgraph store needs a Memgraph Enterprise licence (SHOW LICENSE INFO)")
ENTERPRISE_TYPES = ("enterprise", "ai_platform", "oem")


def configured() -> bool:
    return bool(os.environ.get(ENV_URI))


_drivers: dict[tuple[str, str, str | None], Any] = {}


def _driver(grants: str | None) -> Any:
    """A driver per URI, login and grant token.

    Memgraph applies changed privileges to a connection only after it reconnects, so connections
    opened under one apply's privileges are not reused after the next apply.
    """
    uri = os.environ.get(ENV_URI)
    if not uri:
        raise BackendError(f"the memgraph store needs {ENV_URI} (and {ENV_USER}, {ENV_PASSWORD})")
    try:
        import neo4j
    except ImportError as e:  # pragma: no cover - the extra is part of the dev install
        raise BackendError("the memgraph store needs the neo4j driver: pip install 'governed-ontology[memgraph]'") from e
    user = os.environ.get(ENV_USER, "")
    key = (uri, user, grants)
    if key not in _drivers:
        _drivers[key] = neo4j.GraphDatabase.driver(uri, auth=(user, os.environ.get(ENV_PASSWORD, "")),
                                                   notifications_min_severity="OFF")
    return _drivers[key]


def compile_user(spec: Spec, database: str, role: str, uses: set[str]) -> list[str]:
    """The privileges of role's Memgraph user on spec's graph: read the labels role reads, nothing else.

    uses: roles whose privileges role inherits (PostgreSQL USAGE), deciding which labels it reads.
    """
    name = principal(spec.graph, role)
    out = [f"GRANT DATABASE {database} TO {name}", f"GRANT MATCH TO {name}"]
    for l in spec.labels.values():
        if not set(l.readers) & uses:
            continue
        if l.is_edge:
            out += [f"GRANT READ ON EDGES OF TYPE :{l.name} TO {name}",
                    f"GRANT READ {{*}} ON EDGES OF TYPE :{l.name} TO {name}"]
        else:
            # EXACTLY: a node that carries any other label too (a closed version, the marker) stays hidden
            out += [f"GRANT READ ON NODES CONTAINING LABELS :{l.name} MATCHING EXACTLY TO {name}",
                    f"GRANT READ {{*}} ON NODES CONTAINING LABELS :{l.name} MATCHING EXACTLY TO {name}"]
    return out


def render(spec: Spec, database: str = "memgraph") -> str:
    """What apply runs, for each reader as if it belonged to no other role."""
    spec._validate_bolt()
    readers = sorted({r for l in spec.labels.values() for r in l.readers})
    out = [f"// governed_ontology privileges for graph {spec.graph}, ontology version {spec.version}",
           f"// Memgraph database {database}. apply resolves role membership in PostgreSQL: a role that",
           "// inherits a reader gets that reader's labels. Each user is dropped and created again, the",
           "// service login is granted IMPERSONATE_USER on them, and every user named "
           f"{principal(spec.graph, '*')} that the spec no longer needs is dropped."]
    for r in readers:
        n = principal(spec.graph, r)
        out += [f"CREATE USER {n} IDENTIFIED BY '<random>';"]
        out += [c + ";" for c in compile_user(spec, database, r, {r})]
    return "\n".join(out) + "\n"


def _cypher_text(cypher: str) -> str:
    """cypher without comments, string literals or backticked names."""
    out = re.sub(r"/\*.*?\*/", " ", cypher, flags=re.S)
    out = re.sub(r"//[^\n]*", " ", out)
    return re.sub(r"'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|`(?:[^`]|``)*`", "''", out)


_CALL = re.compile(r"(?<![.\w$])CALL\b", re.IGNORECASE)


class MemgraphBackend(Neo4jBackend):
    """Graph in Memgraph Enterprise, enforced by Memgraph's label privileges; governance in PostgreSQL."""

    name = "memgraph"
    product = "Memgraph"
    env_database = ENV_DATABASE
    default_database = "memgraph"
    system_database = "memgraph"  # auth queries run on the default database
    community = COMMUNITY
    time_slices = False  # the neo4j store's time slices and snapshots are databases of their own: not verified here
    _paths_probes = {"bfs": "MATCH ()-[*BFS ..3]->(m) RETURN DISTINCT elementId(m)"}

    _grants: str | None = None  # the grant token the driver's connections were opened under

    def _new_driver(self) -> Any:
        return _driver(self._grants)

    def _use_grants(self, token: str | None) -> None:
        if token != self._grants:
            self._grants, self._drv = token, None

    def _unfinished_apply(self, graph: str) -> bool:
        unfinished = super()._unfinished_apply(graph)
        if not unfinished:
            rec = self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g RETURN m.grants AS t", g=graph)
            self._use_grants(rec[0]["t"] if rec else None)
        return unfinished

    def edition(self) -> str:
        info = {r[0]: r[1] for r in self._run("SHOW LICENSE INFO")}
        ok = info.get("is_valid") is True and info.get("license_type") in ENTERPRISE_TYPES
        return "enterprise" if ok else "community"

    def _marker_constraint(self) -> None:
        # Memgraph's form; creating it again is a no-op
        self._run(f"CREATE CONSTRAINT ON (m:{MARKER}) ASSERT m.slot IS UNIQUE")

    def _label_names(self, tx: Any) -> dict[str, bool]:
        # no db.labels(); a scan, as SHOW NODE_LABELS INFO needs a server flag
        names = {r["l"]: False for r in tx.run("MATCH (n) UNWIND labels(n) AS l RETURN DISTINCT l")}
        names |= {r["t"]: True for r in tx.run("MATCH ()-[r]->() RETURN DISTINCT type(r) AS t")}
        return names

    def _users(self) -> set[str]:
        return {r["user"] for r in self._run("SHOW USERS", system=True)}

    def _create_user(self, s: Any, name: str) -> None:
        s.run(f"CREATE USER {name} IDENTIFIED BY '{secrets.token_urlsafe(32)}'").consume()

    def _drop_user(self, s: Any, name: str) -> None:
        if name in self._users():
            s.run(f"DROP USER {name}").consume()

    def _write_privileges(self, spec: Spec, roles: dict[str, tuple[set[str], set[str]]]) -> None:
        prefix = principal(spec.graph, "")
        users = self._users()
        wanted = sorted(principal(spec.graph, r) for r in roles)
        login = os.environ.get(ENV_USER, "")
        with self._session(system=True) as s:
            # dropped and created again: a user's privileges are only the ones written below
            for stale in sorted(u for u in users if u.startswith(prefix)):
                s.run(f"DROP USER {stale}").consume()
            for role, (uses, _) in sorted(roles.items()):
                self._create_user(s, principal(spec.graph, role))
                for cmd in compile_user(spec, self.database, role, uses):
                    s.run(cmd).consume()
            if wanted and login:
                s.run(f"GRANT IMPERSONATE_USER {', '.join(wanted)} TO {login}").consume()

    def _verify_grants(self, spec: Spec, roles: dict[str, tuple[set[str], set[str]]]) -> None:
        """Probe as every reader and as a user with no grant; a leak stops apply before readers may read.

        A reader whose probes are refused fails too: then nothing was checked.
        """
        rec = self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g RETURN m.grants AS t", g=spec.graph)
        self._use_grants(rec[0]["t"] if rec else None)  # new connections, under the privileges just written
        bad = [r for r in self.audit(spec, sorted(roles), _committed=False) if not r.ok or r.denied]
        bad += [r for r in self.audit_without_grants(spec) if not r.ok]
        if bad:
            raise BackendError("Memgraph's privileges failed apply's probes (a reader saw more than the spec gives "
                               "it, or could not be probed), so they are not used and reads stay refused:\n  "
                               + "\n  ".join(str(r) for r in bad[:20]))

    def audit(self, spec: Spec, roles: list[str], as_of=None, _committed: bool = True):
        results = super().audit(spec, roles, as_of)
        if not _committed:  # apply's own check runs before its grant is recorded
            results = [r for r in results if r.probe != "apply_unfinished"]
        return results

    def _lint(self) -> list:
        return []  # no property conditions in Memgraph's privileges, so no DENY that fails open

    def ensure_indexes(self, spec: Spec) -> int:
        def count() -> int:
            return len(self._run("SHOW INDEX INFO"))
        before = count()
        with self._session() as s:
            for l in spec.labels.values():
                kind = "EDGE INDEX" if l.is_edge else "INDEX"
                s.run(f"CREATE {kind} ON :{l.name}(_key)").consume()
        return count() - before

    def render(self, spec: Spec) -> str:
        return render(spec, self.database)

    def readable_labels(self, graph: str) -> list[tuple[str, bool]]:
        from . import governance
        acting = self._acting(None)
        with self._session() as s:
            names = {n: e for n, e in self._label_names(s).items()
                     if not n.startswith("_") and not n.endswith(CLOSED)}
        if acting is not None:
            try:  # what apply wrote for this role: the applied spec's labels it reads
                shapes = governance.label_shapes(self.conn, graph)
            except Exception:
                shapes = {}
            names = {n: e for n, e in names.items() if n in shapes}
        return sorted(names.items(), key=lambda x: (x[1], x[0]))

    def grant_drift(self, spec: Spec) -> list[str]:
        """Users the spec does not need, or readers without a user.

        Compares users only: the shape of SHOW PRIVILEGES rows for label privileges is not verified,
        so privileges added by hand are found by audit's probes rather than listed here.
        """
        prefix = principal(spec.graph, "")
        wanted = {principal(spec.graph, r) for r in self._roles(spec)}
        users = {u for u in self._users() if u.startswith(prefix)}
        return [f"user {u}: no reader of the spec needs it" for u in sorted(users - wanted)] + \
            [f"user {u}: missing, so its role reads nothing (apply again)" for u in sorted(wanted - users)]

    def _run_as(self, cypher: str, columns: list[str] | None, user: str | None,
                database: str | None = None) -> list[tuple]:
        import neo4j.exceptions as ne
        if _CALL.search(_cypher_text(cypher)):
            raise QueryError("procedure calls are refused on the memgraph store: a procedure may write outside "
                             "the transaction, and Memgraph's label privileges inside procedures are not verified")
        try:
            with self._session(user=user, read=True) as s:
                # Memgraph runs a write in a read session unless it is in an explicit transaction;
                # this one is never committed
                tx = s.begin_transaction()
                try:
                    result = tx.run(cypher)
                    rows = [tuple(r.values()) for r in result]
                    keys = result.keys()
                finally:
                    tx.rollback()
        except ne.Neo4jError as e:
            msg = e.message or str(e)
            if user is not None and re.search(r"impersonat", msg, re.I):
                raise PermissionDenied(f"cannot read as {user}: {msg}") from e
            if re.search(r"not authorized|enough permission|privilege", msg, re.I):
                raise PermissionDenied(msg) from e
            if isinstance(e, ne.ClientError):
                raise QueryError(msg) from e
            raise
        except ne.ConfigurationError as e:
            raise QueryError(str(e)) from e
        if columns is not None and len(keys) != len(columns):
            raise QueryError(f"the query returns {len(keys)} column(s) and columns names {len(columns)}")
        return rows
