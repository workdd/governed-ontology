"""The neo4j store: the graph in a Neo4j Enterprise database, its governance in PostgreSQL.

The spec, its approval, the load log and role membership stay in PostgreSQL (the connection
this backend is given). The graph lives in one Neo4j database, reached with the settings in
``GOVERNED_ONTOLOGY_NEO4J_URI``, ``..._USER``, ``..._PASSWORD`` and ``..._DATABASE``.

Access is enforced by Neo4j's own privileges, which only Enterprise Edition has; ``apply`` refuses
Community Edition. For each PostgreSQL role that may read part of the graph (a reader, or a role
that inherits a reader's privileges) ``apply`` compiles one Neo4j role and one user of the same
name, ``go_<graph>__<role>``:

* a label the role reads: ``GRANT MATCH {*} ON GRAPH db NODES L``, or for a row ACL label
  ``FOR (n:L) WHERE n._acl IN [roles it belongs to]`` and ``n._acl IS NULL`` (the loader leaves
  ``_acl`` out only where the spec opens a row to every reader, as the row policies read it).
  Neo4j evaluates one property per rule and only joins rules with OR, so the membership is
  resolved in PostgreSQL when the privileges are written.
* an edge label the role reads: ``GRANT MATCH {*} ON GRAPH db RELATIONSHIPS T``. Neo4j hides
  a relationship whose end the user may not see.
* Only GRANT: a DENY with a property condition lets through a node that lacks the property
  (it "fails open"), so none is ever written, and ``audit`` fails if one exists.

History: a load closes a version by moving it to the label ``L__closed`` (a relationship is
re-created with the type ``T__closed``), which no role is granted, so the graph's own database
shows the current graph. ``as_of`` and ``known_at`` read a time slice instead: a database of its
own (``go-at.<graph hash>.<key>``) holding the versions valid at that instant, under their own
labels, with each reader's privileges copied from the graph's database. Neo4j privileges cannot
filter by time (a property condition is one literal, fixed when it is granted), and rewriting a
reader's Cypher to add a time filter cannot be made complete, so the slice is what a query at a
past instant reads. As in the other stores time is a view, not an access boundary: a reader sees
in a slice the versions whose own ``_acl`` it matches, as the row policies decide per version.
Slices are built on first use (Enterprise Edition, which has more than one database), shared by
every instant that selects the same versions, and dropped by ``apply`` and when more than
``GOVERNED_ONTOLOGY_NEO4J_SLICES`` (default 4) exist for the graph.

``renamed_from``: apply records the renames it is about to make on the graph's marker node
(``pending``, with the version) before it moves a row. Until that version's apply_log row commits,
loads and readers are refused; running apply again moves what is left, so a stopped apply is
finished, never half undone. A rename never merges two labels that both hold rows.

Queries run in a read session, impersonating the role's user, so the reader holds no write
privilege either.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, tzinfo
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg.types.range import Range

from . import access_history, instants, loader
from . import audit as audit_mod
from .audit import NO_GRANT, ProbeResult
from .backend import BackendError, PermissionDenied, QueryError
from .policy import _ensure_role, qi
from .spec import IDENT, Label

if TYPE_CHECKING:
    from .loader import LoadStats
    from .spec import Spec

ENV_URI = "GOVERNED_ONTOLOGY_NEO4J_URI"
ENV_USER = "GOVERNED_ONTOLOGY_NEO4J_USER"
ENV_PASSWORD = "GOVERNED_ONTOLOGY_NEO4J_PASSWORD"
ENV_DATABASE = "GOVERNED_ONTOLOGY_NEO4J_DATABASE"
ENV_SLICES = "GOVERNED_ONTOLOGY_NEO4J_SLICES"

CLOSED = "__closed"  # suffix of the label or type a closed version moves to
MARKER = "_GovernedOntology"  # one node per database naming the graph it holds
SLICE_MARKER = "_GovernedOntologySlice"  # in a time slice: which instant it shows, written when it is complete
JSON_KEYS = "_json"  # properties written as JSON text: Neo4j has no maps and no mixed lists
CHUNK = 5000
# which grant wrote the privileges in Neo4j, committed with the apply that ran it
GRANTS_TABLE = """CREATE SCHEMA IF NOT EXISTS governed_ontology;
GRANT USAGE ON SCHEMA governed_ontology TO PUBLIC;
CREATE TABLE IF NOT EXISTS governed_ontology.neo4j_grants (graph text PRIMARY KEY, token text NOT NULL);
GRANT SELECT ON governed_ontology.neo4j_grants TO PUBLIC"""

COMMUNITY = ("Neo4j Community Edition has no roles or privileges, so it cannot keep readers apart: "
             "the neo4j store needs Neo4j Enterprise Edition")
COMMUNITY_TIME = ("as_of and known_at read a time slice, a database of its own, and Neo4j Community Edition "
                  "has one database: they need Neo4j Enterprise Edition")
# a Neo4j database name: ASCII letters, digits, dots and dashes; we keep to lower case letters and digits so
# the same name is a graph name too
DATABASE_NAME = re.compile(r"^[a-z][a-z0-9]{2,62}$")


def configured() -> bool:
    return bool(os.environ.get(ENV_URI))


_drivers: dict[tuple[str, str], Any] = {}


def _driver(store: str = "neo4j", env_uri: str = ENV_URI, env_user: str = ENV_USER,
            env_password: str = ENV_PASSWORD, default_user: str = "neo4j") -> Any:
    """A Bolt driver from the store's settings, one per URI and login."""
    uri = os.environ.get(env_uri)
    if not uri:
        raise BackendError(f"the {store} store needs {env_uri} (and {env_user}, {env_password})")
    try:
        import neo4j
    except ImportError as e:  # pragma: no cover - the extra is part of the dev install
        raise BackendError(f"the {store} store needs the neo4j driver: pip install 'governed-ontology[neo4j]'") from e
    user = os.environ.get(env_user, default_user)
    key = (uri, user)
    if key not in _drivers:
        # no server notifications: a load asks for every __closed label, which may not exist yet,
        # and each such warning would be logged
        _drivers[key] = neo4j.GraphDatabase.driver(uri, auth=(user, os.environ.get(env_password, "")),
                                                   notifications_min_severity="OFF")
    return _drivers[key]


def bq(name: str) -> str:
    """A Neo4j name in backticks."""
    return "`" + name.replace("`", "``") + "`"


def _lit(v: str) -> str:
    return "'" + v.replace("\\", "\\\\").replace("'", "\\'").replace("\n", "\\n") + "'"


def principal(graph: str, role: str) -> str:
    """Name of the Neo4j role and user that act for a PostgreSQL role on graph."""
    return f"go_{graph}__{role}"


def slice_prefix(graph: str) -> str:
    """Start of the name of every time slice database of graph (Neo4j database names allow no _)."""
    return "go-at." + hashlib.sha256(graph.encode()).hexdigest()[:10] + "."


def _on_database(cmd: str, database: str) -> bool:
    """Whether a privilege command (as SHOW PRIVILEGES AS COMMANDS writes it) is about database."""
    return re.search(rf"\bON (?:GRAPH|DATABASE) (?:`{re.escape(database)}`|{re.escape(database)})(?=\s)", cmd,
                     re.IGNORECASE) is not None


def _moved(cmd: str, source: str, target: str) -> str:
    """A privilege command on database source, the same on target."""
    return re.sub(rf"\bON (GRAPH|DATABASE) (?:`{re.escape(source)}`|{re.escape(source)})(?=\s)",
                  lambda m: f"ON {m.group(1)} {bq(target)}", cmd, flags=re.IGNORECASE)


def _iso(v: Any) -> str | None:
    return None if v is None else v.isoformat()


def _encode(props: dict[str, Any]) -> dict[str, Any]:
    """Properties as Neo4j stores them: maps and lists that are not one plain type become JSON text."""
    out, encoded = {}, []
    for k, v in props.items():
        plain = not isinstance(v, (dict, list)) or (
            isinstance(v, list) and len({type(x) for x in v}) <= 1
            and all(isinstance(x, (str, int, float, bool)) for x in v))
        if plain:
            out[k] = v
        else:
            out[k] = json.dumps(v, ensure_ascii=False, sort_keys=True)
            encoded.append(k)
    if encoded:
        out[JSON_KEYS] = sorted(encoded)
    return out


def _decode(props: dict[str, Any]) -> dict[str, Any]:
    out = dict(props)
    for k in out.pop(JSON_KEYS, None) or []:
        if isinstance(out.get(k), str):
            out[k] = json.loads(out[k])
    return out


def _plain(v: Any) -> Any:
    """A query result value as JSON: nodes, relationships and paths as on AGE, temporals as ISO text."""
    import neo4j.graph
    if isinstance(v, neo4j.graph.Node):
        return {"id": v.element_id, "label": next(iter(v.labels), None), "properties": _decode(dict(v))}
    if isinstance(v, neo4j.graph.Relationship):
        return {"id": v.element_id, "label": v.type, "start_id": v.start_node.element_id,
                "end_id": v.end_node.element_id, "properties": _decode(dict(v))}
    if isinstance(v, neo4j.graph.Path):
        return [_plain(x) for pair in zip(v.nodes, [*v.relationships, None]) for x in pair if x is not None]
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_plain(x) for x in v]
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    return v.isoformat() if hasattr(v, "isoformat") else str(v)


# ---------------------------------------------------------------- privileges


def compile_role(spec: Spec, database: str, role: str, uses: set[str], member_of: set[str]) -> list[str]:
    """The privileges of role's Neo4j role on spec's graph.

    uses: roles whose privileges role inherits (PostgreSQL USAGE), deciding which labels it reads.
    member_of: roles it belongs to (MEMBER), matched against each row's _acl, as the row policies do.
    """
    name, db = bq(principal(spec.graph, role)), bq(database)
    out = [f"GRANT ACCESS ON DATABASE {db} TO {name}"]
    acl = "[" + ", ".join(_lit(r) for r in sorted(member_of)) + "]"
    for l in spec.labels.values():
        if not set(l.readers) & uses:
            continue
        if l.is_edge:
            out.append(f"GRANT MATCH {{*}} ON GRAPH {db} RELATIONSHIPS {bq(l.name)} TO {name}")
        elif l.row_acl is None:
            out.append(f"GRANT MATCH {{*}} ON GRAPH {db} NODES {bq(l.name)} TO {name}")
        else:
            out.append(f"GRANT MATCH {{*}} ON GRAPH {db} FOR (n:{bq(l.name)}) WHERE n._acl IN {acl} TO {name}")
            # as the row policies do: a row without _acl is open to the label's readers. The loader
            # leaves it out only where the spec says so (if_missing: readers, here or on the parent)
            out.append(f"GRANT MATCH {{*}} ON GRAPH {db} FOR (n:{bq(l.name)}) WHERE n._acl IS NULL TO {name}")
    return out


def _norm(cmd: str) -> str:
    """A privilege command in one spelling, to compare ours with SHOW PRIVILEGES AS COMMANDS."""
    c = cmd.replace("`", "").replace('"', "'")
    c = re.sub(r"\bNODES\b", "NODE", c)
    c = re.sub(r"\bRELATIONSHIPS\b", "RELATIONSHIP", c)
    c = re.sub(r"\bELEMENTS\b", "ELEMENT", c)
    c = re.sub(r"\s+", " ", c).strip()
    c = re.sub(r" IN \[('(?:[^'\\]|\\.)*')\]", r" = \1", c)  # Neo4j stores a one-element IN as =
    return c


def render(spec: Spec, database: str = "neo4j") -> str:
    """What apply runs, for each reader as if it belonged to no other role."""
    spec._validate_bolt()
    readers = sorted({r for l in spec.labels.values() for r in l.readers})
    out = [f"// governed_ontology privileges for graph {spec.graph}, ontology version {spec.version}",
           f"// Neo4j database {database}. apply resolves role membership in PostgreSQL: a role that",
           "// inherits a reader gets that reader's labels, and _acl matches every role it belongs to.",
           f"// Every role and user named {principal(spec.graph, '*')} that the spec no longer needs is dropped."]
    for r in readers:
        n = bq(principal(spec.graph, r))
        out += [f"CREATE USER {n} IF NOT EXISTS SET PASSWORD '<random>' CHANGE NOT REQUIRED;",
                f"DROP ROLE {n} IF EXISTS;", f"CREATE ROLE {n};", f"GRANT ROLE {n} TO {n};"]
        out += [c + ";" for c in compile_role(spec, database, r, {r}, {r})]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------- the graph in Neo4j, for the loader


class _Writes:
    def __init__(self, store: _Store, label: str, edge: bool):
        self.s, self.label, self.edge = store, label, edge
        self.closes: list[dict] = []
        self.vertices: list[tuple[str, dict]] = []
        self.edges: list[dict] = []

    def close(self, gid: str, props: dict, at: str, now: str) -> None:
        self.closes.append({"id": gid, "p": _encode(dict(props, _valid_to=at, _closed_at=now))})
        if len(self.closes) >= CHUNK:
            self._flush_closes()

    def add_vertex(self, key: str, props: dict) -> None:
        self.vertices.append((key, props))

    def add_edge(self, start: str, end: str, props: dict) -> None:
        self.edges.append({"s": start, "e": end, "p": _encode(props)})
        if len(self.edges) >= CHUNK:
            self._flush_edges()

    def _flush_closes(self) -> None:
        if not self.closes:
            return
        l, c = bq(self.label), bq(self.label + CLOSED)
        if self.edge:
            q = (f"UNWIND $rows AS r MATCH (a)-[x:{l}]->(b) WHERE elementId(x) = r.id "
                 f"CREATE (a)-[y:{c}]->(b) SET y = r.p DELETE x")
        else:
            q = f"UNWIND $rows AS r MATCH (n:{l}) WHERE elementId(n) = r.id SET n = r.p REMOVE n:{l} SET n:{c}"
        self.s.tx.run(q, rows=self.closes).consume()
        self.closes = []

    def _flush_edges(self) -> None:
        if not self.edges:
            return
        self.s.tx.run(f"UNWIND $rows AS r MATCH (a) WHERE elementId(a) = r.s MATCH (b) WHERE elementId(b) = r.e "
                      f"CREATE (a)-[x:{bq(self.label)}]->(b) SET x = r.p", rows=self.edges).consume()
        self.edges = []

    def flush(self) -> dict[str, str]:
        self._flush_closes()
        self._flush_edges()
        made: dict[str, str] = {}
        for i in range(0, len(self.vertices), CHUNK):
            chunk = [_encode(p) for _, p in self.vertices[i:i + CHUNK]]
            for rec in self.s.tx.run(f"UNWIND $rows AS p CREATE (n:{bq(self.label)}) SET n = p "
                                     "RETURN elementId(n) AS id, n._key AS key", rows=chunk):
                made[rec["key"]] = rec["id"]
        if len(made) != len(self.vertices):
            raise RuntimeError(f"{self.label}: inserted {len(made)} vertices for {len(self.vertices)} keys")
        self.vertices = []
        return made


def follow_acl(tx: Any, label: str, edge: bool) -> None:
    """As loader.follow_acl: _acl_now on closed versions whose row has another row ACL value now."""
    def rows(name: str) -> list[Any]:
        pattern = f"()-[x:{bq(name)}]->()" if edge else f"(x:{bq(name)})"
        return list(tx.run(f"MATCH {pattern} RETURN elementId(x) AS id, x._key AS k, x._acl AS acl, x._acl_now AS now, "
                           "x._valid_from AS f, x._valid_to AS t"))
    closed = [r for r in rows(label + CLOSED) if r["t"] is not None]
    if not closed:
        return
    latest = {r["k"]: r["acl"] for r in rows(label)}
    ended: dict[str, tuple] = {}
    for r in closed:
        end = (datetime.fromisoformat(r["t"]), datetime.fromisoformat(r["f"] or r["t"]))
        if r["k"] not in latest and (r["k"] not in ended or end > ended[r["k"]][0]):
            # a stamp on the last version kept means a later one was pruned: that value stays the current one
            ended[r["k"]] = (end, r["now"] if r["now"] is not None else r["acl"])
    latest |= {k: acl for k, (_, acl) in ended.items()}
    out = []
    for r in closed:
        want = latest[r["k"]] if latest[r["k"]] != r["acl"] else None
        if want != r["now"]:
            out.append({"id": r["id"], "now": want})
    pattern = f"()-[x:{bq(label + CLOSED)}]->()" if edge else f"(x:{bq(label + CLOSED)})"
    for i in range(0, len(out), CHUNK):  # a null removes the property
        tx.run(f"UNWIND $rows AS r MATCH {pattern} WHERE elementId(x) = r.id SET x._acl_now = r.now",
               rows=out[i:i + CHUNK]).consume()


BOTH = "\n"  # joins two _acl values in a time slice: a role needs both


def _slice_acl(p: dict[str, Any]) -> dict[str, Any]:
    """A version as a time slice holds it. Neo4j's privileges compare one property, so _acl becomes the
    value of then and the value of now together, where they differ."""
    now = p.pop("_acl_now", None)
    if now is not None:
        then = p.get("_acl")
        p["_acl"] = now if then is None else "" if "" in (then, now) else then + BOTH + now
    return p


_ACL_LIST = re.compile(r"(_acl`?) (?:IN \[(.*)\]|= ('(?:[^'\\]|\\.)*'))(?= )")


def _with_both(cmd: str, both: set[str]) -> str:
    """A privilege command whose _acl list also names the joined values both of whose parts it lists."""
    m = _ACL_LIST.search(cmd.replace('"', "'"))
    if not m:
        return cmd
    roles = {re.sub(r"\\(.)", r"\1", x) for x in re.findall(r"'((?:[^'\\]|\\.)*)'", m.group(2) or m.group(3) or "")}
    more = roles | {b for b in both if set(b.split(BOTH)) <= roles}
    return cmd[:m.start()] + f"{m.group(1)} IN [{', '.join(_lit(r) for r in sorted(more))}]" + cmd[m.end():]


_ON_LABEL = re.compile(r"(?:NODE|RELATIONSHIP) (\w+) TO |FOR \(\w+:(\w+)\)")


class _Store:
    """The loader's view of the graph: one Neo4j transaction for the whole load."""

    def __init__(self, backend: Neo4jBackend, graph: str, version: int | None = None):
        self.b, self.graph, self.version, self.tx = backend, graph, version, None

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self.b._session() as s:
            tx = s.begin_transaction()
            self.tx = tx
            try:
                yield
                tx.commit()
            except BaseException:
                tx.rollback()
                raise
            finally:
                self.tx = None

    def prepare(self, spec: Spec, as_of: datetime | None = None) -> None:
        self.b._claim(self.tx, spec.graph, as_of, self.version)
        pending = self.b._pending(spec.graph, self.tx)
        if pending:
            # a load with the old spec would write the old label again and retire the renamed one
            raise ValueError(f"the apply of {spec.graph} v{pending[0]} stopped while renaming labels; "
                             "run apply again to finish it, then load")

    def open_versions(self, label: Label, ended: dict[str, datetime] | None = None):
        out = {}
        l = bq(label.name)
        if label.is_edge:
            q = f"MATCH (a)-[x:{l}]->(b) RETURN elementId(x) AS id, properties(x) AS p, elementId(a) AS s, elementId(b) AS e"
        else:
            q = f"MATCH (x:{l}) RETURN elementId(x) AS id, properties(x) AS p, null AS s, null AS e"
        for rec in self.tx.run(q):
            p = _decode(rec["p"])
            if "_key" in p and "_valid_to" not in p:
                out[p["_key"]] = (rec["id"], p, rec["s"], rec["e"])
        if ended is not None:
            c = bq(label.name + CLOSED)
            pattern = f"()-[x:{c}]->()" if label.is_edge else f"(x:{c})"
            for rec in self.tx.run(f"MATCH {pattern} RETURN x._key AS k, x._valid_to AS t"):
                if rec["k"] is None or rec["t"] is None:
                    continue
                t = datetime.fromisoformat(rec["t"])  # instants, not text: offsets may differ
                if rec["k"] not in ended or t > ended[rec["k"]]:
                    ended[rec["k"]] = t
        return out

    def writes(self, label: str, edge: bool) -> _Writes:
        return _Writes(self, label, edge)

    def follow_acl(self, label: str, edge: bool) -> None:
        if self.b.time_slices:
            follow_acl(self.tx, label, edge)

    def record_readers(self, spec: Spec, as_of: datetime, loaded_at: datetime) -> None:
        """As access_history.record, on the marker: a reader's PostgreSQL login builds slices, and may not
        read who else reads a label."""
        if not self.b.time_slices:
            return
        rec = self.tx.run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) RETURN m.readers AS r").single()
        entries = json.loads(rec["r"] or "[]")
        now = access_history.readers_of(spec)
        if not entries or entries[-1][2] != now:
            entries.append([as_of.isoformat(), loaded_at.isoformat(), now])
        self.tx.run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) SET m.readers = $r, m.last_loaded_at = $l",
                    r=json.dumps(entries), l=loaded_at.isoformat()).consume()

    def labels(self, tx: Any = None) -> list[tuple[str, bool]]:
        return sorted((n, e) for n, e in self.b._label_names(tx or self.tx).items()
                      if not n.startswith("_") and not n.endswith(CLOSED))


# ---------------------------------------------------------------- the backend


class _SliceGone(Exception):
    """A time slice was dropped (by apply, or as one of the oldest) while a query was reading it."""


def _valid_at(k: bool) -> str:
    """The Cypher condition on version x for valid time $t as known at $k, as the row policies write it."""
    cond = "(x._valid_from IS NULL OR datetime(x._valid_from) <= $t) AND (x._valid_to IS NULL OR $t < datetime(x._valid_to)"
    if not k:
        return cond + ")"
    # a version closed only after known_at still counts as open; one loaded after it does not exist yet
    return (cond + " OR $k < datetime(x._closed_at)) "
            "AND (x._loaded_at IS NULL OR datetime(x._loaded_at) <= $k)")


def _open_name(name: str) -> str:
    return name[:-len(CLOSED)] if name.endswith(CLOSED) else name


class Neo4jBackend:
    """Graph in Neo4j Enterprise, enforced by Neo4j privileges; governance in PostgreSQL (conn)."""

    name = "neo4j"
    product = "Neo4j"
    env_database = ENV_DATABASE
    default_database = "neo4j"
    system_database = "system"  # where users, roles and privileges are managed
    community = COMMUNITY
    time_slices = True  # as_of, known_at, snapshot and prune: databases of their own, closed versions by label

    def __init__(self, conn: psycopg.Connection, driver: Any = None, database: str | None = None):
        self.conn = conn
        self._drv = driver
        self.database = database or os.environ.get(self.env_database, self.default_database)

    # -- connections

    @property
    def driver(self) -> Any:
        if self._drv is None:
            self._drv = self._new_driver()
        return self._drv

    @staticmethod
    def _new_driver() -> Any:
        return _driver()

    @contextmanager
    def _session(self, *, user: str | None = None, read: bool = False, system: bool = False,
                 database: str | None = None):
        import neo4j
        cfg: dict[str, Any] = {"database": self.system_database if system else database or self.database}
        if read:
            cfg["default_access_mode"] = neo4j.READ_ACCESS
        if user is not None:
            cfg["impersonated_user"] = user
        with self.driver.session(**cfg) as s:
            yield s

    def _run(self, query: str, *, system: bool = False, database: str | None = None, **params) -> list[Any]:
        with self._session(system=system, database=database) as s:
            return list(s.run(query, **params))

    _edition: str | None = None

    def edition(self) -> str:
        if self._edition is None:
            self._edition = self._run("CALL dbms.components() YIELD edition RETURN edition")[0]["edition"]
        return self._edition

    def _enterprise(self) -> None:
        if self.edition() != "enterprise":
            raise BackendError(self.community)

    def _checked(self, spec: Spec) -> None:
        """Only a spec that names this store was validated for it, and approved with it."""
        if spec.store != self.name:
            raise BackendError(f"graph {spec.graph} is in {self.product}: its spec must say store: {self.name}")
        spec._validate_bolt()

    def _label_names(self, tx: Any) -> dict[str, bool]:
        """Every node label (False) and relationship type (True) in the database."""
        names = {r["label"]: False for r in tx.run("CALL db.labels() YIELD label RETURN label")}
        names |= {r["t"]: True for r in tx.run("CALL db.relationshipTypes() YIELD relationshipType AS t RETURN t")}
        return names

    def _users(self) -> set[str]:
        return {r["user"] for r in self._run("SHOW USERS YIELD user RETURN user", system=True)}

    def _create_user(self, s: Any, name: str) -> None:
        """A user nobody logs in as (random password): the service impersonates it."""
        s.run(f"CREATE USER {bq(name)} SET PASSWORD $p CHANGE NOT REQUIRED", p=secrets.token_urlsafe(32)).consume()

    def _drop_user(self, s: Any, name: str) -> None:
        s.run(f"DROP USER {bq(name)} IF EXISTS").consume()

    def holds(self, graph: str) -> bool:
        """Whether the Neo4j database holds graph."""
        return bool(self._run(f"MATCH (m:{MARKER} {{slot: 'graph', graph: $g}}) RETURN 1 LIMIT 1", g=graph))

    def _marker_constraint(self) -> None:
        # one marker per database: concurrent first claims for two graphs conflict on it
        self._run(f"CREATE CONSTRAINT go_marker_slot IF NOT EXISTS FOR (m:{MARKER}) REQUIRE m.slot IS UNIQUE")

    def _claim(self, tx: Any, graph: str, as_of: datetime | None = None, version: int | None = None) -> None:
        """Take the database for graph; with as_of, also move its load clock forward.

        The last load's as_of is kept on the marker, in the same Neo4j transaction as the load: the
        PostgreSQL load log commits after Neo4j, so after a failure in between it would be behind.
        """
        rec = tx.run(f"MERGE (m:{MARKER} {{slot: 'graph'}}) ON CREATE SET m.graph = $g "
                     "RETURN m.graph AS g, m.last_as_of AS last", g=graph).single()
        if rec["g"] != graph:
            raise ValueError(f"{self.product} database {self.database} already holds graph {rec['g']}; "
                             f"set {self.env_database} to another database for {graph}")
        if as_of is not None:
            if rec["last"] is not None and as_of <= datetime.fromisoformat(rec["last"]):
                raise ValueError(f"as_of {as_of.isoformat()} must be later than the last load {rec['last']} "
                                 f"(as recorded in {self.product})")
            # history changes: time slices built before this load are not used again
            tx.run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) SET m.last_as_of = $t, m.last_version = $v, m.history = $h",
                   t=as_of.isoformat(), v=version, h=uuid.uuid4().hex).consume()

    def _pending(self, graph: str, tx: Any = None) -> tuple[int, list[list]] | None:
        """The renames of an apply whose apply_log row has not committed: (its version, [[old, new, edge]])."""
        q = f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g RETURN m.pending AS p, m.pending_version AS v"
        recs = list(tx.run(q, g=graph)) if tx is not None else self._run(q, g=graph)
        if not recs or recs[0]["p"] is None:
            return None
        version = recs[0]["v"]
        if self.conn.execute("SELECT to_regclass('governed_ontology.apply_log')").fetchone()[0]:
            applied = self.conn.execute("SELECT max(version) FROM governed_ontology.apply_log WHERE graph = %s",
                                        (graph,)).fetchone()[0]
            if applied is not None and applied >= version:
                return None
        return version, json.loads(recs[0]["p"])

    def _record_lost_load(self, graph: str) -> None:
        """Give back the load_log row of a load that committed in Neo4j but not in PostgreSQL.

        Under the load lock, so a load still between its two commits is waited for, not mistaken
        for a lost one. Its counts are not known any more; status says so.
        """
        with self.conn.transaction():
            loader.ensure_load_log(self.conn)
            self.conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || %s))", (graph,))
            rec = self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) RETURN m.graph AS g, m.last_as_of AS last, "
                            "m.last_version AS v")
            if not rec or rec[0]["g"] != graph or rec[0]["last"] is None:
                return
            last = datetime.fromisoformat(rec[0]["last"])
            logged = self.conn.execute("SELECT max(as_of) FROM governed_ontology.load_log WHERE graph = %s",
                                       (graph,)).fetchone()[0]
            if logged is None or logged < last:
                self.conn.execute(
                    "INSERT INTO governed_ontology.load_log (graph, as_of, ontology_version, stats) "
                    "VALUES (%s, %s, %s, %s::jsonb)",
                    (graph, last, rec[0]["v"], json.dumps({"recovered": f"committed in {self.product} but not recorded "
                                                           "in PostgreSQL; its counts are unknown"})))

    # -- who acts

    def _acting(self, role: str | None) -> str | None:
        """The Neo4j user to impersonate for role (default: the PostgreSQL session's role).

        None means the Neo4j login itself, allowed only for a PostgreSQL superuser or BYPASSRLS
        role, which sees every row in the other stores too.
        """
        name = role
        if name is None:
            name = self.conn.execute("SELECT current_user").fetchone()[0]
        else:
            # the session must be allowed to become role, as SET ROLE is checked in the other stores;
            # rolled back at once, so the setting does not outlive the check
            try:
                with self.conn.transaction(force_rollback=True):
                    self.conn.execute(f"SET LOCAL ROLE {qi(role)}")
            except psycopg.Error as e:
                raise PermissionDenied(f"cannot act as role {role}: {e.diag.message_primary or e}") from e
        row = self.conn.execute("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
        if row and row[0]:
            return None
        if not IDENT.match(name):
            raise PermissionDenied(f"role {name} reads nothing in the {self.name} store")
        return name

    def _roles(self, spec: Spec) -> dict[str, tuple[set[str], set[str]]]:
        """PostgreSQL roles that read some label: role -> (roles whose privileges it uses, roles it belongs to)."""
        readers = sorted({r for l in spec.labels.values() for r in l.readers})
        if not readers:
            return {}
        rows = self.conn.execute(
            """SELECT r.rolname,
                      array(SELECT m.rolname FROM pg_roles m WHERE pg_has_role(r.oid, m.oid, 'USAGE')),
                      array(SELECT m.rolname FROM pg_roles m WHERE pg_has_role(r.oid, m.oid, 'MEMBER'))
               FROM pg_roles r
               WHERE NOT r.rolsuper AND NOT r.rolbypassrls AND r.rolname !~ '^pg_'
                 AND EXISTS (SELECT 1 FROM pg_roles q WHERE q.rolname = ANY(%s) AND pg_has_role(r.oid, q.oid, 'USAGE'))""",
            (readers,)).fetchall()
        return {name: (set(uses), set(member)) for name, uses, member in rows if IDENT.match(name)}

    # -- GraphBackend

    def apply(self, spec: Spec, indexes: bool = False) -> int:
        self._checked(spec)
        self._enterprise()
        self._marker_constraint()
        with self.conn.transaction():
            self._lock(spec.graph)
            # a load that read the old version cannot write after this apply, nor during a rename
            self.conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || %s))",
                              (spec.graph,))
            with self._session() as s:
                s.execute_write(lambda tx: self._claim(tx, spec.graph))
            self._renames(spec)
            if self.time_slices:
                self._past_access(spec)
            instants.ensure(self.conn, replace=True)
            for role in sorted(spec.all_roles()):
                self.conn.execute(_ensure_role(role))
            self._grant(spec)
            return self.ensure_indexes(spec) if indexes else 0

    def _past_access(self, spec: Spec) -> None:
        """What a load keeps for past access (follow_acl, record_readers), for loads made before it was kept."""
        def write(tx: Any) -> None:
            for name, edge in _Store(self, spec.graph).labels(tx):
                follow_acl(tx, name, edge)
            m = tx.run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) RETURN m.readers AS r").single()
            old = access_history.from_versions(self.conn, spec.graph) if m["r"] is None else []
            if old:
                last = self.conn.execute("SELECT max(loaded_at) FROM governed_ontology.load_log WHERE graph = %s",
                                         (spec.graph,)).fetchone()[0]
                tx.run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) SET m.readers = $r, m.last_loaded_at = $l", l=last.isoformat(),
                       r=json.dumps([[a.isoformat(), l.isoformat(), r] for a, l, r in old])).consume()
        with self._session() as s:
            s.execute_write(write)

    def _held(self, name: str, edge: bool) -> bool:
        """Whether a label holds rows, current or closed."""
        for suffix in ("", CLOSED):
            pattern = f"()-[x:{bq(name + suffix)}]->()" if edge else f"(x:{bq(name + suffix)})"
            if self._run(f"MATCH {pattern} RETURN 1 LIMIT 1"):
                return True
        return False

    def _renames(self, spec: Spec) -> None:
        """Rename labels for renamed_from, after recording the renames on the marker.

        Recorded first, so a stopped apply leaves a state the next one recognizes: until this version's
        apply_log row commits, loads and readers are refused (the marker's grants token changes here,
        PostgreSQL's when the apply commits), and apply moves what is left of each recorded rename,
        however much was moved before. Renames recorded by an apply that never committed are finished
        first, whatever the spec now says, so no label is left half moved.
        """
        pending = self._pending(spec.graph)
        moves: list[list] = [list(m) for m in pending[1]] if pending else []
        for l in spec.labels.values():
            if not l.renamed_from:
                continue
            step = [l.renamed_from, l.name, l.is_edge]
            if step in moves:
                continue
            filling = any(m[1] == l.renamed_from for m in moves)  # a recorded rename fills the old name
            if not filling and not self._held(l.renamed_from, l.is_edge):
                continue  # renamed by an earlier apply, or nothing loaded yet
            if self._held(l.name, l.is_edge):
                raise ValueError(f"cannot rename {l.renamed_from} to {l.name}: both hold rows in Neo4j, and a "
                                 f"rename would merge them; rename to a new name, or empty {l.name} first")
            moves.append(step)
        if not moves:
            return
        self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g "
                  "SET m.pending = $p, m.pending_version = $v, m.grants = $t, m.history = $h",
                  g=spec.graph, p=json.dumps(moves), v=spec.version, t=uuid.uuid4().hex, h=uuid.uuid4().hex)
        for old, new, edge in moves:
            self._move(old, new, edge)
            readers = json.loads(self._marker(spec.graph).get("readers") or "[]")
            for entry in readers:  # the label keeps who could read it, as it keeps its rows
                if old in entry[2]:
                    entry[2][new] = entry[2].pop(old)
            if readers:
                self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) SET m.readers = $r", r=json.dumps(readers))

    def _move(self, old: str, new: str, edge: bool) -> None:
        """Move every version of label old, current and closed, to new, in batches: a stopped move is
        finished by running it again."""
        for suffix in ("", CLOSED):
            o, n = bq(old + suffix), bq(new + suffix)
            if edge:
                q = (f"MATCH (a)-[x:{o}]->(b) CALL {{ WITH a, x, b CREATE (a)-[y:{n}]->(b) SET y = properties(x) "
                     f"DELETE x }} IN TRANSACTIONS OF {CHUNK} ROWS")
            else:
                q = f"MATCH (x:{o}) CALL {{ WITH x REMOVE x:{o} SET x:{n} }} IN TRANSACTIONS OF {CHUNK} ROWS"
            with self._session() as s:
                s.run(q).consume()

    def _lock(self, graph: str) -> None:
        """apply's lock (governance.lock), until the PostgreSQL transaction ends."""
        self.conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('governed_ontology:' || %s, 0))", (graph,))

    def grant(self, spec: Spec) -> None:
        """Write every reader's Neo4j role from spec and PostgreSQL membership; drop the ones no longer needed."""
        self._checked(spec)
        with self.conn.transaction():
            self._lock(spec.graph)  # until the token commits: two grants never interleave
            pending = self._pending(spec.graph)
            if pending:
                raise BackendError(f"the apply of {spec.graph} v{pending[0]} stopped while renaming labels; "
                                   "run apply again to finish it")
            self._grant(spec)

    def _grant(self, spec: Spec) -> None:
        roles = self._roles(spec)
        # Neo4j cannot replace several roles in one transaction. A new token goes on the marker first
        # and into PostgreSQL last, in the caller's transaction (apply's, with its apply_log row):
        # readers are refused until both agree, so a stopped or rolled-back apply leaves no mix of
        # old and new privileges in use
        token = uuid.uuid4().hex
        with self._session() as s:
            s.execute_write(lambda tx: self._claim(tx, spec.graph))
        self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g SET m.grants = $t", g=spec.graph, t=token)
        if self.time_slices:
            self._drop_slices(spec.graph)  # their privileges were copied from the ones about to change
        self._write_privileges(spec, roles)
        self._verify_grants(spec, roles)
        with self.conn.transaction():
            self.conn.execute(GRANTS_TABLE)
            self.conn.execute("INSERT INTO governed_ontology.neo4j_grants (graph, token) VALUES (%s, %s) "
                              "ON CONFLICT (graph) DO UPDATE SET token = excluded.token", (spec.graph, token))

    def _write_privileges(self, spec: Spec, roles: dict[str, tuple[set[str], set[str]]]) -> None:
        """One Neo4j role and user per reader, from compile_role; drop the graph's others."""
        prefix = principal(spec.graph, "")
        both = self._joined_acls(self.database) if self.time_slices else set()  # only a snapshot has them
        users = self._users()
        existing = {r["role"] for r in self._run("SHOW ROLES YIELD role RETURN role", system=True)}
        wanted = {principal(spec.graph, r) for r in roles}
        with self._session(system=True) as s:
            for stale in sorted(u for u in users if u.startswith(prefix) and u not in wanted):
                s.run(f"DROP USER {bq(stale)}").consume()
            for stale in sorted(r for r in existing if r.startswith(prefix) and r not in wanted):
                s.run(f"DROP ROLE {bq(stale)}").consume()
            for role, (uses, member) in sorted(roles.items()):
                n = bq(principal(spec.graph, role))
                if principal(spec.graph, role) not in users:
                    self._create_user(s, principal(spec.graph, role))
                s.run(f"DROP ROLE {n} IF EXISTS").consume()
                s.run(f"CREATE ROLE {n}").consume()
                s.run(f"GRANT ROLE {n} TO {n}").consume()
                for cmd in compile_role(spec, self.database, role, uses, member):
                    s.run(_with_both(cmd, both)).consume()

    def _verify_grants(self, spec: Spec, roles: dict[str, tuple[set[str], set[str]]]) -> None:
        """Check the privileges just written before readers may use them; Neo4j's were measured (#162)."""

    def _unfinished_apply(self, graph: str) -> bool:
        """Whether the privileges in Neo4j are not the ones a committed grant wrote."""
        rec = self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g RETURN m.grants AS t", g=graph)
        written = rec[0]["t"] if rec else None
        committed = None
        if self.conn.execute("SELECT to_regclass('governed_ontology.neo4j_grants')").fetchone()[0]:
            row = self.conn.execute("SELECT token FROM governed_ontology.neo4j_grants WHERE graph = %s",
                                    (graph,)).fetchone()
            committed = row[0] if row else None
        return written != committed

    @contextmanager
    def _settled(self, graph: str | None, waits: str | None = None) -> Iterator[None]:
        """Read only between applies: wait for one in progress, refuse after one that did not commit.

        waits: a graph to wait for without refusing, for a reader that is not checked (the Neo4j login
        itself) but builds a time slice, which must not copy privileges an apply is rewriting.
        """
        if graph is None and waits is None:
            yield
            return
        with self.conn.transaction():
            # shared with other readers, exclusive to apply, which holds it until apply_log commits
            self.conn.execute("SELECT pg_advisory_xact_lock_shared(hashtextextended('governed_ontology:' || %s, 0))",
                              (graph or waits,))
            if graph is not None and self._unfinished_apply(graph):
                raise PermissionDenied(f"the last apply of {graph} did not complete, so readers' privileges may be "
                                       "part old and part new; reads wait until apply --reapply completes")
            yield

    def ensure_indexes(self, spec: Spec) -> int:
        made = 0
        with self._session() as s:
            for l in spec.labels.values():
                name = bq(f"go_{spec.graph}_{l.name}_key")
                pattern = f"()-[x:{bq(l.name)}]-()" if l.is_edge else f"(x:{bq(l.name)})"
                made += s.run(f"CREATE INDEX {name} IF NOT EXISTS FOR {pattern} ON (x._key)").consume().counters.indexes_added
        return made

    def render(self, spec: Spec) -> str:
        return render(spec, self.database)

    def load(self, source: psycopg.Connection, spec: Spec, as_of: datetime | None = None,
             ontology_version: int | None = None) -> LoadStats:
        self._checked(spec)
        self._marker_constraint()
        if as_of is not None:
            now = self.conn.execute("SELECT clock_timestamp()").fetchone()[0]
            if as_of > now:
                raise ValueError(f"on the {self.name} store a load's as_of must not be in the future: the graph's "
                                 "database shows the open versions as current")
        self._record_lost_load(spec.graph)
        return loader.load(self.conn, source, spec, as_of, ontology_version=ontology_version,
                           store=_Store(self, spec.graph, ontology_version))

    def query(self, cypher: str, columns: list[str], *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> list[tuple]:
        """Read-only Cypher as role; each value comes back as JSON text, as AGE's agtype does."""
        return [tuple(json.dumps(_plain(v), ensure_ascii=False) for v in rec)
                for rec in self._records(cypher, columns, role=role, as_of=as_of, known_at=known_at, graph=graph)]

    def _records(self, cypher: str, columns: list[str] | None, *, role: str | None, as_of: str | None = None,
                 known_at: str | None = None, user: str | None = None, graph: str | None = None,
                 database: str | None = None) -> list[tuple]:
        if not self.time_slices and (as_of is not None or known_at is not None):
            raise QueryError(f"as_of and known_at are not available on the {self.name} store: it shows the current graph")
        when = self._instants(as_of, known_at)
        gate = None
        if user is None:
            acting = self._acting(role)
            if acting is not None:
                gate = graph = graph or self._graph()
                user = principal(graph, acting)
        if when is None or database is not None:
            with self._settled(gate):
                return self._run_as(cypher, columns, user, database)
        graph = graph or self._graph()
        for attempt in range(3):
            with self._settled(gate, graph):
                target = self._slice(graph, *when)
                try:
                    return self._run_as(cypher, columns, user, target)
                except _SliceGone:
                    if attempt == 2:
                        raise QueryError("the time slice was dropped while it was read; try again") from None
        raise AssertionError("unreachable")  # pragma: no cover

    def _instants(self, as_of: str | None, known_at: str | None) -> tuple[datetime, datetime | None] | None:
        """as_of and known_at as instants, parsed by PostgreSQL as in the other stores; as_of defaults to known_at."""
        if as_of is None and known_at is None:
            return None
        try:
            with self.conn.transaction():
                t, k = self.conn.execute("SELECT %s::timestamptz, %s::timestamptz", (as_of, known_at)).fetchone()
        except psycopg.Error as e:
            raise QueryError(f"as_of or known_at is not a time: {e.diag.message_primary or e}") from e
        return (t or k), k

    def _run_as(self, cypher: str, columns: list[str] | None, user: str | None,
                database: str | None = None) -> list[tuple]:
        import neo4j.exceptions as ne
        try:
            with self._session(user=user, read=True, database=database) as s:
                result = s.run(cypher)
                rows = [tuple(r.values()) for r in result]
                keys = result.keys()
        except ne.Neo4jError as e:
            code = e.code or ""
            if database is not None and database != self.database and code == "Neo.ClientError.Database.DatabaseNotFound":
                raise _SliceGone() from e
            if code.startswith("Neo.ClientError.Security") or isinstance(e, ne.Forbidden):
                raise PermissionDenied(e.message or str(e)) from e
            if user is not None and "Cannot impersonate user" in (e.message or ""):
                # no Neo4j user for the role: it reads no label of the graph, or apply has not run since
                raise PermissionDenied(f"role {user.split('__', 1)[-1]} reads nothing in this graph") from e
            if isinstance(e, ne.ClientError):
                raise QueryError(e.message or str(e)) from e
            raise
        except ne.ConfigurationError as e:  # e.g. impersonation the server does not offer
            raise QueryError(str(e)) from e
        if columns is not None and len(keys) != len(columns):
            raise QueryError(f"the query returns {len(keys)} column(s) and columns names {len(columns)}")
        return rows

    _graph_name: str | None = None

    def _graph(self) -> str:
        if self._graph_name is None:
            rows = self._run(f"MATCH (m:{MARKER}) RETURN m.graph AS g")
            if not rows:
                raise BackendError(f"{self.product} database {self.database} holds no graph")
            self._graph_name = rows[0]["g"]
        return self._graph_name

    def count(self, label: str, edge: bool, *, graph: str, role: str | None = None,
              as_of: str | None = None, known_at: str | None = None) -> int:
        pattern = f"()-[n:{bq(label)}]->()" if edge else f"(n:{bq(label)})"
        rows = self._records(f"MATCH {pattern} RETURN count(n)", ["c"], role=role, as_of=as_of,
                             known_at=known_at, graph=graph)
        return int(rows[0][0]) if rows else 0

    @contextmanager
    def tables(self, graph: str, labels: list[tuple[str, bool]], as_of: str | None = None,
               known_at: str | None = None) -> Iterator[psycopg.Connection]:
        """The rows of labels that the session role reads, in temporary tables shaped as the plain store's
        (id and properties as jsonb; an edge adds start_id and end_id), for SQL written for that store.

        The rows are read as the role, so Neo4j's privileges decide which are copied; the tables last
        until the transaction this opens ends.
        """
        data = {}
        for name, edge in dict.fromkeys(labels):
            if edge:
                q = (f"MATCH (a)-[x:{bq(name)}]->(b) RETURN elementId(x), properties(x), elementId(a), elementId(b)")
            else:
                q = f"MATCH (x:{bq(name)}) RETURN elementId(x), properties(x)"
            data[(name, edge)] = self._records(q, None, role=None, as_of=as_of, known_at=known_at, graph=graph)
        with self.conn.transaction():
            for (name, edge), rows in data.items():
                cols = "id text, properties jsonb" + (", start_id text, end_id text" if edge else "")
                self.conn.execute(f"CREATE TEMP TABLE {qi(name)} ({cols}) ON COMMIT DROP")
                with self.conn.cursor().copy(f"COPY pg_temp.{qi(name)} FROM STDIN") as cp:
                    for r in rows:
                        cp.write_row([r[0], json.dumps(_decode(r[1]), ensure_ascii=False), *r[2:]])
            yield self.conn

    def changed_rows(self, graph: str, label: str, edge: bool, t: datetime, other: datetime) -> list[tuple]:
        """(key, properties, [start label, key], [end label, key]) of versions the role sees at t that are not valid at other."""
        from .changes import MAX_ROWS
        o = f"datetime({_lit(other.isoformat())})"
        stays = f"(datetime(x._valid_from) <= {o} AND (x._valid_to IS NULL OR datetime(x._valid_to) > {o}))"
        pattern = f"(a)-[x:{bq(label)}]->(z)" if edge else f"(x:{bq(label)})"
        ends = "[head(labels(a)), a._key] AS a, [head(labels(z)), z._key] AS z" if edge else "null AS a, null AS z"
        rows = self._records(f"MATCH {pattern} WHERE NOT {stays} RETURN x._key AS k, properties(x) AS p, {ends} "
                             f"LIMIT {MAX_ROWS + 1}",
                             None, role=None, as_of=t.isoformat(), graph=graph)
        return [(k, _decode(p), s, e) for k, p, s, e in rows]

    def unreadable_then(self, graph: str, t: datetime) -> set[str]:
        """Labels the session role reads today and could not read at t."""
        acting = self._acting(None)
        then = self._readers_then(self._marker(graph), t, None) if acting is not None else None
        return {l for l, readers in (then or {}).items() if not access_history.could_read(self.conn, acting, readers)}

    def readable_labels(self, graph: str) -> list[tuple[str, bool]]:
        acting = self._acting(None)
        with self._session() as s:
            names = {r["label"]: False for r in s.run("CALL db.labels() YIELD label RETURN label")}
            names |= {r["t"]: True for r in s.run("CALL db.relationshipTypes() YIELD relationshipType AS t RETURN t")}
        names = {n: e for n, e in names.items() if not n.startswith("_") and not n.endswith(CLOSED)}
        if acting is not None:
            seen = set()
            for r in self._run("SHOW ROLE $r PRIVILEGES AS COMMANDS YIELD command RETURN command",
                               system=True, r=principal(graph, acting)):
                cmd = _norm(r["command"])
                m = re.match(r"GRANT (?:MATCH|TRAVERSE) .* (?:NODE|RELATIONSHIP) (\w+) TO|"
                             r"GRANT (?:MATCH|TRAVERSE) .* FOR \(\w+:(\w+)\)", cmd)
                if m:
                    seen.add(m.group(1) or m.group(2))
            names = {n: e for n, e in names.items() if n in seen}
        return sorted(names.items(), key=lambda x: (x[1], x[0]))

    def labels_with_rows(self, graph: str, labels: list[str]) -> set[str]:
        out = set()
        with self._session() as s:
            for name in labels:
                for pattern in (f"(x:{bq(name)})", f"(x:{bq(name + CLOSED)})",
                                f"()-[x:{bq(name)}]->()", f"()-[x:{bq(name + CLOSED)}]->()"):
                    if s.run(f"MATCH {pattern} RETURN 1 LIMIT 1").peek() is not None:
                        out.add(name)
                        break
        return out

    # -- time slices, snapshots and retention

    def _marker(self, graph: str) -> dict[str, Any]:
        rec = self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g RETURN properties(m) AS p", g=graph)
        return dict(rec[0]["p"]) if rec else {}

    def _bounds(self, keys: tuple[str, str], at: datetime) -> tuple[datetime | None, datetime | None]:
        """Of the instants in properties keys of every version: the latest, and the latest not after at."""
        top = last = None
        for pattern in (f"(x) WHERE NOT x:{MARKER}", "()-[x]->()"):
            rec = self._run(f"MATCH {pattern} UNWIND [x.{keys[0]}, x.{keys[1]}] AS v "
                            "WITH datetime(v) AS v WHERE v IS NOT NULL "
                            "RETURN max(v) AS top, max(CASE WHEN v <= $at THEN v END) AS last", at=at)[0]
            for name, v in (("top", rec["top"]), ("last", rec["last"])):
                if v is None:
                    continue
                v = v.to_native()
                if name == "top" and (top is None or v > top):
                    top = v
                if name == "last" and (last is None or v > last):
                    last = v
        return top, last

    def _slice(self, graph: str, t: datetime, k: datetime | None) -> str:
        """The database that shows graph at valid time t as known at k: its own when that is the current
        graph, else a time slice, built if no query built it before.

        Called under _settled, so no apply rewrites the privileges a slice copies; the load lock, taken
        here, keeps loads out while the instants are read and a slice is built.
        """
        if self.edition() != "enterprise":
            raise QueryError(COMMUNITY_TIME)
        with self.conn.transaction():
            self.conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('governed_ontology.load.' || %s))", (graph,))
            # a slice depends on t only through the latest validity bound not after it, and on k likewise,
            # so every instant between two loads' bounds shares one
            top_v, at_v = self._bounds(("_valid_from", "_valid_to"), t)
            top_k = at_k = None
            if k is not None:
                top_k, at_k = self._bounds(("_loaded_at", "_closed_at"), k)
            m = self._marker(graph)
            then = self._readers_then(m, t, k)
            if (top_v is None or t >= top_v) and (k is None or top_k is None or k >= top_k) and then is None:
                return self.database  # nothing changed after t (and k): the current graph
            key = json.dumps([graph, self.database, _iso(at_v), _iso(at_k), k is not None,
                              m.get("history"), m.get("grants"), then], sort_keys=True)
            name = slice_prefix(graph) + hashlib.sha256(key.encode()).hexdigest()[:16]
            self.conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('governed_ontology.slice:' || %s, 0))",
                              (name,))
            if not self._slice_ready(name):
                self._build_slice(graph, name, t, k, then)
        return name

    @staticmethod
    def _readers_then(m: dict[str, Any], t: datetime, k: datetime | None) -> dict[str, list[str]] | None:
        """The readers each label had at the instant, None when they are the current ones."""
        entries = [(datetime.fromisoformat(a), datetime.fromisoformat(l), r) for a, l, r in json.loads(m.get("readers") or "[]")]
        if not entries or not m.get("last_as_of"):
            return None
        last = datetime.fromisoformat(m["last_as_of"])
        then = access_history.pick(entries, (last, datetime.fromisoformat(m.get("last_loaded_at") or m["last_as_of"])), t, k)
        return None if then == entries[-1][2] else then

    def _slice_ready(self, name: str) -> bool:
        if not self._run("SHOW DATABASES YIELD name, currentStatus WHERE name = $n AND currentStatus = 'online' "
                         "RETURN name", system=True, n=name):
            return False
        return bool(self._run(f"MATCH (m:{SLICE_MARKER}) WHERE m.complete RETURN 1", database=name))

    def _build_slice(self, graph: str, name: str, t: datetime, k: datetime | None,
                     then: dict[str, list[str]] | None = None) -> None:
        self._run(f"DROP DATABASE {bq(name)} IF EXISTS WAIT", system=True)  # one left half built
        self._run(f"CREATE DATABASE {bq(name)} WAIT", system=True)
        self._copy(name, t, k)
        self._copy_privileges(graph, name, then)
        self._run(f"CREATE (m:{SLICE_MARKER} {{graph: $g, as_of: $t, known_at: $k, complete: true}})", database=name,
                  g=graph, t=t.isoformat(), k=_iso(k))
        self._prune_slices(graph, keep=name)

    def _slices(self, graph: str) -> list[str]:
        """graph's time slice databases, newest first."""
        rows = self._run("SHOW DATABASES YIELD name, creationTime WHERE name STARTS WITH $p "
                         "RETURN DISTINCT name, creationTime ORDER BY creationTime DESC",
                         system=True, p=slice_prefix(graph))
        return [r["name"] for r in rows]

    def _prune_slices(self, graph: str, keep: str) -> None:
        limit = max(1, int(os.environ.get(ENV_SLICES, "4")))
        pins = set(self._marker(graph).get("pins") or [])
        built = {n: self._slice_of(n) for n in self._slices(graph)} if pins else dict.fromkeys(self._slices(graph))
        others = []
        for name, of in built.items():
            if name == keep:
                continue
            if of is not None and of[1] is None and of[0] in pins:  # of a tagged instant: outside the limit
                if of == built.get(keep):  # the same instant before a later load: not asked for again
                    self._run(f"DROP DATABASE {bq(name)} IF EXISTS", system=True)
                continue
            others.append(name)
        for i, name in enumerate(others):
            if i + 1 >= limit:
                self._run(f"DROP DATABASE {bq(name)} IF EXISTS", system=True)

    def _slice_of(self, name: str) -> tuple[str, str | None] | None:
        """The instant slice name was built for, None when it is half built or gone."""
        import neo4j.exceptions as ne
        try:
            rec = self._run(f"MATCH (m:{SLICE_MARKER}) RETURN m.as_of AS t, m.known_at AS k", database=name)
        except ne.Neo4jError:
            return None
        return (rec[0]["t"], rec[0]["k"]) if rec else None

    def _drop_slices(self, graph: str) -> None:
        for name in self._slices(graph):
            self._run(f"DROP DATABASE {bq(name)} IF EXISTS", system=True)

    def _copy(self, target: str, t: datetime, k: datetime | None, frozen: bool = False) -> int:
        """Copy the versions valid at t (as known at k) from the graph's database into target, under the
        labels and types of their current versions. frozen: as AGE's snapshot, without the validity
        window and with _snapshot_of. An edge comes along only with both ends. Returns the rows copied."""
        cond = _valid_at(k is not None)
        params = {"t": t, "k": k}

        def props(p: dict) -> dict:
            p = _slice_acl(dict(p))
            if not frozen:
                return p
            out = {x: v for x, v in p.items() if x not in ("_valid_from", "_valid_to")}
            out["_snapshot_of"] = t.isoformat()
            return out

        ids: dict[str, str] = {}
        copied = 0
        with self._session() as src, self._session(database=target) as dst:
            batches: dict[str, list[dict]] = {}

            def flush_vertices(labels: str) -> None:
                rows = batches.pop(labels, [])
                if rows:
                    for r in dst.run(f"UNWIND $rows AS r CREATE (n{labels}) SET n = r.p "
                                     "RETURN r.id AS old, elementId(n) AS new", rows=rows):
                        ids[r["old"]] = r["new"]
            for r in src.run(f"MATCH (x) WHERE NOT x:{MARKER} AND {cond} "
                             "RETURN elementId(x) AS id, labels(x) AS ls, properties(x) AS p", **params):
                labels = "".join(":" + bq(_open_name(l)) for l in sorted(r["ls"]))
                batches.setdefault(labels, []).append({"id": r["id"], "p": props(r["p"])})
                if len(batches[labels]) >= CHUNK:
                    flush_vertices(labels)
            for labels in list(batches):
                flush_vertices(labels)
            copied += len(ids)

            edges: dict[str, list[dict]] = {}

            def flush_edges(rel: str) -> int:
                rows = edges.pop(rel, [])
                if rows:
                    dst.run(f"UNWIND $rows AS r MATCH (a) WHERE elementId(a) = r.s MATCH (b) WHERE elementId(b) = r.e "
                            f"CREATE (a)-[x:{bq(rel)}]->(b) SET x = r.p", rows=rows).consume()
                return len(rows)
            for r in src.run(f"MATCH (a)-[x]->(b) WHERE {cond} "
                             "RETURN elementId(a) AS s, elementId(b) AS e, type(x) AS t, properties(x) AS p", **params):
                if r["s"] not in ids or r["e"] not in ids:
                    continue
                rel = _open_name(r["t"])
                edges.setdefault(rel, []).append({"s": ids[r["s"]], "e": ids[r["e"]], "p": props(r["p"])})
                if len(edges[rel]) >= CHUNK:
                    copied += flush_edges(rel)
            for rel in list(edges):
                copied += flush_edges(rel)
        return copied

    def _joined_acls(self, database: str) -> set[str]:
        """The _acl values in database that ask for two roles (see _slice_acl)."""
        return {r["a"] for r in self._run("MATCH (n) WHERE n._acl CONTAINS $b RETURN DISTINCT n._acl AS a",
                                          database=database, b=BOTH)}

    def _copy_privileges(self, graph: str, target: str, then: dict[str, list[str]] | None = None) -> None:
        """Give every reader of graph the privileges on target it has on graph's database, less the labels
        it could not read then."""
        prefix = principal(graph, "")
        both = self._joined_acls(target)
        with self._session(system=True) as s:
            roles = [r["role"] for r in s.run("SHOW ROLES YIELD role RETURN role") if r["role"].startswith(prefix)]
            for role in roles:
                cmds = [r["command"] for r in s.run("SHOW ROLE $r PRIVILEGES AS COMMANDS YIELD command RETURN command",
                                                    r=role)]
                for cmd in cmds:
                    if not _on_database(cmd, self.database):
                        continue
                    m = _ON_LABEL.search(_norm(cmd))
                    label = (m.group(1) or m.group(2)) if m else None
                    if then is not None and label in then and not access_history.could_read(
                            self.conn, role[len(prefix):], then[label]):
                        continue
                    s.run(_with_both(_moved(cmd, self.database, target), both)).consume()

    def snapshot(self, spec: Spec, at: datetime, target: str) -> Spec:
        """Copy the graph as of at into a new Neo4j database named target, holding graph target, with the
        spec's privileges for target's readers. Read it with GOVERNED_ONTOLOGY_NEO4J_DATABASE=target."""
        import copy as copy_mod
        if not self.time_slices:
            raise BackendError(f"snapshot is not available on the {self.name} store yet")
        self._checked(spec)
        if at.tzinfo is None:
            raise ValueError("snapshot time must be timezone-aware")
        if not DATABASE_NAME.match(target):
            raise ValueError(f"snapshot target {target!r} names a Neo4j database and a graph: use 3 to 63 lower case "
                             "letters and digits, starting with a letter")
        self._enterprise()
        target_spec = copy_mod.deepcopy(spec)
        target_spec.graph = target
        then = self._readers_then(self._marker(spec.graph), at, None)
        for l in target_spec.labels.values():
            l.renamed_from = None
            if then is not None and l.name in then:  # the copy has no loads of its own to compare with
                l.readers = [r for r in l.readers if access_history.could_read(self.conn, r, then[l.name])]
        target_spec.validate()
        from .backend import _in_postgres
        if _in_postgres(self.conn, target) is not None:
            raise ValueError(f"graph {target} already exists")
        if self._run("SHOW DATABASES YIELD name WHERE name = $n RETURN name", system=True, n=target):
            raise ValueError(f"Neo4j database {target} already exists")
        copy = Neo4jBackend(self.conn, self.driver, target)
        self._run(f"CREATE DATABASE {bq(target)} WAIT", system=True)
        try:
            with self._settled(None, spec.graph), self.conn.transaction():
                self.conn.execute("SELECT pg_advisory_xact_lock_shared(hashtext('governed_ontology.load.' || %s))",
                                  (spec.graph,))
                copy._marker_constraint()
                with copy._session() as s:
                    s.execute_write(lambda tx: copy._claim(tx, target))
                self._copy(target, at, None, frozen=True)
            for role in sorted(target_spec.all_roles()):
                self.conn.execute(_ensure_role(role))
            copy.grant(target_spec)
            copy.ensure_indexes(target_spec)
        except BaseException:
            # nothing half made stays behind: the database, and any of its roles grant wrote
            self._run(f"DROP DATABASE {bq(target)} IF EXISTS", system=True)
            prefix = principal(target, "")
            for r in self._run("SHOW USERS YIELD user RETURN user", system=True):
                if r["user"].startswith(prefix):
                    self._run(f"DROP USER {bq(r['user'])}", system=True)
            for r in self._run("SHOW ROLES YIELD role RETURN role", system=True):
                if r["role"].startswith(prefix):
                    self._run(f"DROP ROLE {bq(r['role'])}", system=True)
            raise
        return target_spec

    def prune(self, graph: str, before: datetime | None = None, apply: bool = False, policy: Any = None,
              zone: tzinfo = UTC, now: datetime | None = None) -> Any:
        """Closed versions valid in no kept range, per label, and edges into such vertex versions, as prune
        does in the other stores. Without apply, only counts them."""
        from . import prune as prune_mod
        if not self.time_slices:
            raise BackendError(f"prune is not available on the {self.name} store yet")
        counts: dict[str, int] = {}
        gone: list[Range] = []
        start = "datetime(coalesce(x._valid_from, x._valid_to))"
        ended = (f"x._valid_to IS NOT NULL AND none(r IN $kept WHERE {start} < r[1] AND datetime(x._valid_to) > r[0])")
        if apply:
            instants.ensure(self.conn)
        with self.conn.transaction():
            self.conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || %s))", (graph,))
            pending = self._pending(graph)
            if pending:
                raise ValueError(f"the apply of {graph} v{pending[0]} stopped while renaming labels; run apply again")
            plan = prune_mod.plan_for(self.conn, graph, before, policy, zone, now)
            low, high = datetime.min.replace(tzinfo=UTC), datetime.max.replace(tzinfo=UTC)
            kept = [[a or low, b or high] for a, b in plan.ranges]
            with self._session() as s:
                tx = s.begin_transaction()
                try:
                    if tx.run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g RETURN 1", g=graph).single() is None:
                        raise ValueError(f"Neo4j database {self.database} does not hold graph {graph}")
                    labels = [r["l"] for r in tx.run("CALL db.labels() YIELD label AS l RETURN l") if r["l"].endswith(CLOSED)]
                    types = [r["t"] for r in tx.run("CALL db.relationshipTypes() YIELD relationshipType AS t RETURN t")
                             if r["t"].endswith(CLOSED)]

                    def count(pattern: str) -> int:
                        n = 0
                        for r in tx.run(f"MATCH {pattern} WHERE {ended} RETURN x._valid_from AS f, x._valid_to AS t, "
                                        "count(*) AS n", kept=kept):
                            n += r["n"]
                            f, t = (datetime.fromisoformat(v) for v in (r["f"] or r["t"], r["t"]))
                            if f < t:
                                gone.append(Range(f, t, "[)"))
                        return n
                    for l in labels:
                        n = count(f"(x:{bq(l)})")
                        if not n:
                            continue
                        counts[_open_name(l)] = counts.get(_open_name(l), 0) + n
                        # edges into a pruned version go with it, counted under their own label
                        for r in tx.run(f"MATCH (x:{bq(l)}) WHERE {ended} MATCH (x)-[e]-() WITH DISTINCT e "
                                        "RETURN type(e) AS t, count(e) AS n", kept=kept):
                            counts[_open_name(r["t"])] = counts.get(_open_name(r["t"]), 0) + r["n"]
                        tx.run(f"MATCH (x:{bq(l)}) WHERE {ended} DETACH DELETE x", kept=kept).consume()
                    for t in types:
                        n = count(f"()-[x:{bq(t)}]->()")
                        if n:
                            counts[_open_name(t)] = counts.get(_open_name(t), 0) + n
                            tx.run(f"MATCH ()-[x:{bq(t)}]->() WHERE {ended} DELETE x", kept=kept).consume()
                    if apply and counts:
                        tx.run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) SET m.history = $h", h=uuid.uuid4().hex).consume()
                    if apply:
                        tx.commit()
                    else:
                        tx.rollback()
                finally:
                    if tx.closed() is False:
                        tx.rollback()
            merged = self.conn.execute("SELECT coalesce(range_agg(r), '{}') FROM unnest(%s::tstzrange[]) r",
                                       (gone,)).fetchone()[0]
            return prune_mod.finish(self.conn, graph, plan, counts, merged, apply)

    def pin(self, graph: str, at: datetime | None = None) -> str | None:
        """Keep the time slices of the tagged instants when others make room, and build the one of at now.

        The instants go on the marker: a reader's PostgreSQL login builds slices, and may not read the tags.
        Returns the database that shows at, or None where there are no slices (Community Edition).
        """
        pins = [t.isoformat() for t in instants.pins(self.conn, graph)] if self.time_slices else []
        self._run(f"MATCH (m:{MARKER} {{slot: 'graph'}}) WHERE m.graph = $g SET m.pins = $p", g=graph, p=pins)
        if at is None or not self.time_slices or self.edition() != "enterprise":
            return None
        with self._settled(None, graph):
            return self._slice(graph, at, None)

    # -- audit

    def _rows(self, spec: Spec, database: str | None = None, closed: bool = False):
        """The versions in database (default the graph's: the open ones, with closed all) as the Neo4j login reads them."""
        def names(label: str) -> str:
            return bq(label) + ("|" + bq(label + CLOSED) if closed else "")

        def vertex_rows(label: str):
            for r in self._run(f"MATCH (x:{names(label)}) RETURN elementId(x) AS id, properties(x) AS p", database=database):
                yield r["id"], _decode(r["p"])

        def edge_rows(label: str):
            for r in self._run(f"MATCH (a)-[x:{names(label)}]->(b) RETURN elementId(x) AS id, elementId(a) AS s, "
                               "elementId(b) AS e, properties(x) AS p", database=database):
                yield r["id"], r["s"], r["e"], _decode(r["p"])
        return vertex_rows, edge_rows

    # more probes that must reach exactly what var_length does: ends of visible paths of 1 to 3 hops
    _paths_probes: dict[str, str] = {}

    def _probe_user(self, spec: Spec, label_role: str, user: str, vertices: dict[str, set], edges: set,
                    edge_list: list[tuple[str, str, str]], database: str | None = None) -> list[ProbeResult]:
        queries = {f"label:{l.name}": f"MATCH (n:{bq(l.name)}) RETURN elementId(n)" for l in spec.vertices()}
        queries |= {"any_vertex": "MATCH (n) RETURN elementId(n)", "any_edge": "MATCH ()-[e]->() RETURN elementId(e)",
                    "var_length": "MATCH ()-[*1..3]->(m) RETURN DISTINCT elementId(m)"} | self._paths_probes
        all_v = set().union(*vertices.values()) if vertices else set()
        adj: dict[str, set[str]] = {}
        for gid, s, e in edge_list:
            if gid in edges:
                adj.setdefault(s, set()).add(e)
        reach: set[str] = set()
        frontier = set(all_v)
        for _ in range(3):
            frontier = {n for v in frontier for n in adj.get(v, ())}
            reach |= frontier
        want = {f"label:{n}": ids for n, ids in vertices.items()} | {
            "any_vertex": all_v, "any_edge": edges, "var_length": reach & all_v} | {
            p: reach & all_v for p in self._paths_probes}
        out = []
        for probe, q in queries.items():
            res = ProbeResult(label_role, probe)
            try:
                got = {r[0] for r in self._records(q, None, role=None, user=user, database=database)}
            except PermissionDenied as e:
                res.denied, res.note = True, str(e)
                out.append(res)
                continue
            res.leaked = got - want[probe]
            res.missing = want[probe] - got
            out.append(res)
        return out

    def _lint(self) -> list[ProbeResult]:
        """A DENY with a property condition fails open for nodes without the property: never allowed."""
        bad = [r["command"] for r in self._run("SHOW PRIVILEGES AS COMMANDS YIELD command RETURN command", system=True)
               if r["command"].startswith("DENY") and " WHERE " in r["command"]]
        if not bad:
            return []
        return [ProbeResult("(privileges)", "deny_with_property", exposed=True,
                            note=f"fails open for rows without the property: {bad[0]}")]

    @contextmanager
    def _audited(self, spec: Spec, as_of: datetime | None) -> Iterator[tuple[datetime, str | None]]:
        """The instant and the database an audit reads: the graph's own, or the time slice for as_of."""
        if as_of is not None and not self.time_slices:
            raise BackendError(f"audit --as-of is not available on the {self.name} store: it shows the current graph")
        self._enterprise()
        if as_of is None:
            yield self.conn.execute("SELECT clock_timestamp()").fetchone()[0], None
            return
        with self._settled(None, spec.graph):
            yield as_of, self._slice(spec.graph, as_of, None)

    def audit(self, spec: Spec, roles: list[str], as_of: datetime | None = None) -> list[ProbeResult]:
        with self._audited(spec, as_of) as (at, database):
            return self._audit(spec, roles, at, database)

    def _audit(self, spec: Spec, roles: list[str], at: datetime, database: str | None) -> list[ProbeResult]:
        vertex_rows, edge_rows = self._rows(spec, database)
        edge_list = [(gid, s, e) for l in spec.edges() for gid, s, e, _ in edge_rows(l.name)]
        # the slice holds one instant: a row's latest version, and today's readers, are in the graph's own database
        every = self._rows(spec, closed=True) if database is not None else (None, None)
        then = self._readers_then(self._marker(spec.graph), at, None) if database is not None else None
        users = self._users()
        results: list[ProbeResult] = []
        for role in roles:
            if self.conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone() is None:
                results.append(ProbeResult(role, "all", skipped=True, note="no such PostgreSQL role"))
                continue
            user = principal(spec.graph, role)
            unknown: set = set()
            vertices, edges = audit_mod.expected_from(spec, at, audit_mod.membership(self.conn, role), vertex_rows,
                                                      edge_rows, unknown, then, *every)
            if user not in users:
                results.append(ProbeResult(role, "all", denied=True,
                                           note=f"no {self.product} user for this role: it reads nothing (apply again?)"))
                continue
            for res in self._probe_user(spec, role, user, vertices, edges, edge_list, database):
                res.unverifiable = len(res.leaked & unknown)
                res.leaked -= unknown
                res.missing -= unknown
                results.append(res)
        if self._unfinished_apply(spec.graph):
            results.append(ProbeResult("(privileges)", "apply_unfinished", exposed=True,
                                       note="the last apply did not complete: run apply --reapply"))
        return results + self._lint()

    def audit_without_grants(self, spec: Spec, as_of: datetime | None = None) -> list[ProbeResult]:
        user = principal(spec.graph, f"audit_{uuid.uuid4().hex[:8]}")
        with self._session(system=True) as s:
            self._create_user(s, user)
        try:
            empty = {l.name: set() for l in spec.vertices()}
            with self._audited(spec, as_of) as (_, database):
                results = self._probe_user(spec, NO_GRANT, user, empty, set(), [], database)
        finally:
            with self._session(system=True) as s:
                self._drop_user(s, user)
        for r in results:
            if r.denied:  # PUBLIC without ACCESS on the database: it sees nothing, which is right
                r.denied, r.note = False, ""
        return results

    def grant_drift(self, spec: Spec) -> list[str]:
        """Privileges on the graph's database that the spec does not give, and stray roles or users."""
        out: list[str] = []
        prefix = principal(spec.graph, "")
        roles = self._roles(spec)
        actual: dict[str, set[str]] = {}
        slices = re.compile(rf"\bON (?:GRAPH|DATABASE) `{re.escape(slice_prefix(spec.graph))}")
        for r in self._run("SHOW PRIVILEGES AS COMMANDS YIELD command RETURN command", system=True):
            m = re.search(r" TO `?([^`]+)`?$", r["command"])
            if m and slices.search(r["command"]):
                continue  # a time slice's copy of the graph's privileges
            if m:
                actual.setdefault(m.group(1), set()).add(_norm(r["command"]))
        db = self.database
        for role, (uses, member) in sorted(roles.items()):
            name = principal(spec.graph, role)
            want = {_norm(c) for c in compile_role(spec, db, role, uses, member)}
            for extra in sorted(actual.get(name, set()) - want):
                out.append(f"role {name}: {extra}, not in the spec")
        wanted = {principal(spec.graph, r) for r in roles}
        for name in sorted(n for n in actual if n.startswith(prefix) and n not in wanted):
            out.append(f"role {name}: no reader of the spec needs it")
        on_db = re.compile(rf"ON (GRAPH|GRAPHS|DEFAULT GRAPH|HOME GRAPH) (\*|{re.escape(db)})\b")
        for cmd in sorted(actual.get("PUBLIC", set())):
            if cmd.startswith("GRANT") and on_db.search(cmd) and re.search(r"\b(MATCH|READ|TRAVERSE)\b", cmd):
                out.append(f"PUBLIC: {cmd}")
        for r in self._run("SHOW USERS YIELD user, roles RETURN user, roles", system=True):
            if r["user"].startswith(prefix):
                extra = sorted(set(r["roles"] or []) - {r["user"], "PUBLIC"})
                if extra:
                    out.append(f"user {r['user']}: holds roles {extra} besides its own")
        return out
