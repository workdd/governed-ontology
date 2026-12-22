"""`governed-ontology start`: the app for one person, from a connection form to their graph.

The server listens on this machine. The command prints a link that works once: opening it gives that browser a
session cookie, and nothing is served without it. A connection typed into the form is kept in memory only, and
neither the page, an error nor the log repeats its password. Building a graph is offered to that one person,
after a preview of who will be able to read what, and builds exactly what the preview showed.
"""

from __future__ import annotations

import hmac
import secrets
import shlex
import threading
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs

import click
import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from . import db, governance, introspect, runs
from .dashboard import DashboardError, Data, check_allowed_host, make_handler
from .spec import IDENT, SpecError

CONNECT_TIMEOUT = 8
MAX_NAMED = 12  # people listed per role in the access preview
STEPS = ("describe", "propose", "approve", "apply", "load")
PAGE = "<!doctype html><html lang=en><meta charset=utf-8>{head}<title>governed-ontology</title><h1>{title}</h1><p>{text}</p>"
REFUSED = PAGE.format(head="", title="Open the link from your terminal",
                      text="The app opens only for the browser that used its link, and each link works once. "
                           "Run <code>governed-ontology start</code> again for a new one.")
# The page moves on by itself: a redirect from a link clicked on another site would arrive without the strict cookie
WELCOME = PAGE.format(head='<meta http-equiv=refresh content="0;url=/">', title="Opening", text='<a href="/">Continue</a>')


def read_address(body: dict) -> str:
    """A connection string from the form: host, port, database, user, password; host may hold a whole address."""
    given = {k: str(body.get(k) or "").strip() for k in ("host", "port", "database", "user")}
    password, host = str(body.get("password") or ""), given["host"]
    if host.startswith(("mysql://", "mariadb://")):
        raise DashboardError("The graph lives in PostgreSQL. To read from MariaDB or MySQL, use "
                             "governed-ontology quickstart --source.")
    try:
        parts = conninfo_to_dict(host) if "://" in host or "=" in host else {"host": host or "localhost"}
        parts |= {k: v for k, v in (("port", given["port"]), ("dbname", given["database"]), ("user", given["user"]),
                                    ("password", password)) if v}
        return make_conninfo(**parts)
    except (psycopg.Error, UnicodeError):
        # libpq's message quotes the address, which may hold a password
        raise DashboardError("This is not a PostgreSQL address. Give a host name, or "
                             "postgresql://user@host:5432/database.") from None


class Start:
    """What one `start` process holds: the way in, the connection, the open graph and a build under way."""

    healthy = None  # no probe looks at one person's app

    def __init__(self, max_age: str | None = None, client=None, model: str = ""):
        self.max_age, self.client, self.model = max_age, client, model
        self.link_key: str | None = secrets.token_urlsafe(32)
        self.session = secrets.token_urlsafe(32)
        self.cookie = "governed_ontology"
        self.dsn: str | None = None
        self.data: Data | None = None
        self.plan: dict[str, Any] | None = None
        self.building: dict[str, Any] | None = None
        self.trouble: str | None = None
        self.lock = threading.Lock()
        self.questions = {"/api/start": self.state}
        acts = {"/api/connect": self.connect, "/api/disconnect": self.disconnect, "/api/open": self.open,
                "/api/preview": self.preview, "/api/build": self.build}
        self.actions = {path: lambda body, cookies, act=act: (act(body), {}) for path, act in acts.items()}

    def mark(self, cookies: str) -> bytes:
        """What the page is told of this server, as an attribute."""
        return b'data-start="1"'

    def shown(self, cookies: str) -> Data | None:
        return self.data

    def begin(self, dsn: str, graph: str | None = None) -> None:
        """Connect as the command line says. What fails is told on the page, where another address can be given."""
        try:
            self._use(dsn, graph)
        except DashboardError as e:
            self.trouble = str(e)
        except psycopg.Error as e:
            self.trouble = self.clean(e)

    def clean(self, e: BaseException, dsn: str | None = None) -> str:
        """An error's text without the connection's password."""
        text = runs.error_text(e)
        try:
            secret = conninfo_to_dict(dsn or self.dsn or "").get("password")
        except psycopg.Error:
            secret = None
        return text.replace(str(secret), "***") if secret else text

    # ---- the way in
    def link(self, host: str) -> str:
        return f"http://{host}/enter?key={self.link_key}"

    def _has_session(self, cookies: str) -> bool:
        try:
            got = SimpleCookie(cookies).get(self.cookie)
        except CookieError:
            return False
        return got is not None and hmac.compare_digest(got.value.encode(), self.session.encode())

    def admit(self, method: str, url, cookies: str) -> tuple[int, str, dict[str, str]] | None:
        """None when the request may go on, else the answer to give: a page, and the cookie for whoever used the link."""
        if self._has_session(cookies):
            return (200, WELCOME, {}) if url.path == "/enter" else None
        if url.path == "/enter" and method == "GET":
            given = parse_qs(url.query).get("key", [""])[-1]
            with self.lock:
                good = self.link_key is not None and hmac.compare_digest(given.encode(), self.link_key.encode())
                if good:
                    self.link_key = None
            if good:
                return 200, WELCOME, {"Set-Cookie": f"{self.cookie}={self.session}; Path=/; HttpOnly; SameSite=Strict"}
        return 403, REFUSED, {}

    # ---- the connection
    def _use(self, dsn: str, graph: str | None = None) -> None:
        try:
            with db.connect(dsn, connect_timeout=CONNECT_TIMEOUT) as conn:
                conn.execute("SELECT 1")
        except (psycopg.Error, UnicodeError, ValueError) as e:
            raise DashboardError(f"Not connected: {self.clean(e, dsn)}") from None
        self.dsn, self.data, self.plan, self.building, self.trouble = dsn, None, None, None, None
        found = self._graphs()
        if graph:
            self.open({"graph": graph})
        elif len(found) == 1:
            self.open(found[0])

    def connect(self, body: dict) -> dict[str, Any]:
        self._not_while_building()
        self._use(read_address(body))
        return self.state()

    def disconnect(self, body: dict) -> dict[str, Any]:
        self._not_while_building()
        self.dsn = self.data = self.plan = self.building = None
        return self.state()

    def _conn(self) -> psycopg.Connection:
        if self.dsn is None:
            raise DashboardError("Connect to a database first.")
        return db.connect(self.dsn, connect_timeout=CONNECT_TIMEOUT)

    def _not_while_building(self) -> None:
        if self.building and self.building["running"]:
            raise DashboardError("A graph is being built. Wait until it is done.")

    def _graphs(self) -> list[dict[str, Any]]:
        """Applied graphs of the database; anyone who may use governed_ontology may read this list."""
        with self._conn() as conn:
            if not self._has(conn, "governed_ontology.apply_log"):
                return []
            rows = conn.execute("SELECT graph, max(version), max(applied_at) FROM governed_ontology.apply_log "
                                "GROUP BY graph ORDER BY graph").fetchall()
        return [{"graph": g, "version": v, "applied_at": t.isoformat()} for g, v, t in rows]

    @staticmethod
    def _has(conn, table: str) -> bool:
        try:
            return conn.execute("SELECT to_regclass(%s) IS NOT NULL AND has_table_privilege(to_regclass(%s), 'SELECT')",
                                (table, table)).fetchone()[0]
        except psycopg.errors.InsufficientPrivilege:  # the schema is closed to this login
            return False

    def open(self, body: dict) -> dict[str, Any]:
        self._not_while_building()
        name = str(body.get("graph") or "")
        if name not in {g["graph"] for g in self._graphs()}:
            raise DashboardError(f"There is no graph {name} in this database.")
        self.data, self.trouble = Data(self.dsn, name, None, self.max_age), None
        return self.state()

    def state(self) -> dict[str, Any]:
        out: dict[str, Any] = {"connected": self.dsn is not None, "graph": self.data.graph if self.data else None,
                               "trouble": self.trouble, "build": self.building and dict(self.building)}
        if self.dsn is None or (self.building and self.building["running"]):
            return out
        graphs = self._graphs()
        with self._conn() as conn:
            i = conn.info
            out["where"] = {"user": i.user, "host": i.host, "port": i.port, "database": i.dbname}
            out["schemas"] = self._schemas(conn, [g["graph"] for g in graphs])
        return out | {"graphs": graphs}

    # ---- building
    @staticmethod
    def _cannot_build(conn) -> str | None:
        """What this login lacks to build a graph here, or None: it makes a schema, a role and policies."""
        superuser, create, role, age = conn.execute(
            "SELECT rolsuper, has_database_privilege(current_database(), 'CREATE'), rolcreaterole, "
            "EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'age') FROM pg_roles WHERE rolname = current_user").fetchone()
        if superuser:
            return None
        if age:  # its catalog takes a new graph from a superuser only
            return "superuser rights, which Apache AGE asks for to make a graph"
        return None if create and role else "CREATEROLE" if create else "CREATE on the database"

    def _schemas(self, conn, graphs: list[str]) -> list[dict[str, Any]]:
        """Schemas with tables this login can read, without the ones that hold graphs."""
        if self._has(conn, "ag_catalog.ag_graph"):
            graphs = graphs + [g for g, in conn.execute("SELECT name::text FROM ag_catalog.ag_graph")]
        rows = conn.execute(
            "SELECT n.nspname, count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE c.relkind IN ('r', 'p') AND NOT c.relispartition AND NOT starts_with(n.nspname, 'pg_') "
            "AND n.nspname <> ALL (%s) AND has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'SELECT') "
            "GROUP BY 1 ORDER BY 2 DESC, 1", (["information_schema", "ag_catalog", "governed_ontology", *graphs],)).fetchall()
        return [{"schema": s, "tables": n} for s, n in rows]

    def preview(self, body: dict) -> dict[str, Any]:
        """The graph that would be built and who could read what in it. Writes nothing."""
        self._not_while_building()
        schema, graph = str(body.get("schema") or ""), str(body.get("graph") or "")
        if not IDENT.match(graph):
            raise DashboardError("A graph name has only letters, digits and _, and starts with a letter or _.")
        taken = [g["graph"] for g in self._graphs()]
        with self._conn() as conn:
            if schema not in {s["schema"] for s in self._schemas(conn, taken)}:
                raise DashboardError(f"There is no schema {schema} with tables this login can read.")
            if conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (graph,)).fetchone() or (
                    self._has(conn, "governed_ontology.ontology_version") and governance.versions(conn, graph)):
                raise DashboardError(f"The name {graph} is taken in this database. Pick another one.")
            lacks = self._cannot_build(conn)
            try:
                tables = introspect.read_schemas(conn, [schema])
                notes = introspect.keys_from_data(conn, tables, schema)
                spec, warnings = introspect.draft_spec(tables, graph, schema, [])
                spec.approvers, spec.min_approvals = [f"{graph}_approver"], 1
                spec.validate()
            except (SpecError, ValueError) as e:
                raise DashboardError(f"No graph can be drafted from {schema}: {e}") from e
            if not spec.vertices():
                raise DashboardError(f"No table in {schema} has a primary key, so there is nothing to make nodes from.")
            people = {r: self._people(conn, r) for r in sorted({r for l in spec.labels.values() for r in l.readers})}
        self.plan = {"id": secrets.token_urlsafe(8), "spec": spec, "tables": tables, "schema": schema}
        return {
            "id": self.plan["id"], "graph": graph, "schema": schema, "approver": spec.approvers[0], "lacks": lacks,
            "labels": [{"label": l.name, "kind": l.kind, "from": l.from_label, "to": l.to_label, "table": l.table,
                        "readers": l.readers} for l in spec.labels.values()],
            "people": [{"role": r, "logins": p[:MAX_NAMED], "more": max(0, len(p) - MAX_NAMED)} for r, p in people.items()],
            "notes": notes + warnings, "model": self.model if self.client else None,
            "command": f"governed-ontology quickstart --dsn postgresql://... --schema {shlex.quote(schema)} --graph {graph}",
        }

    @staticmethod
    def _people(conn, role: str) -> list[str]:
        """Logins that read as the role: itself, or its members. Superusers read everything anyway."""
        return [r for r, in conn.execute(
            "SELECT m.rolname FROM pg_roles m, pg_roles r WHERE r.rolname = %s AND m.rolcanlogin AND NOT m.rolsuper "
            "AND pg_has_role(m.oid, r.oid, 'MEMBER') ORDER BY 1", (role,))]

    def build(self, body: dict) -> dict[str, Any]:
        """Build what the last preview showed, in the background; state() tells how far it is."""
        describe = bool(body.get("describe")) and self.client is not None
        with self._conn() as conn:
            lacks = self._cannot_build(conn)
        if lacks:
            raise DashboardError(f"This login cannot build a graph: it lacks {lacks}.")
        with self.lock:
            self._not_while_building()
            plan = self.plan
            if plan is None or body.get("id") != plan["id"]:
                raise DashboardError("Look at the preview again first: it changed.")
            self.plan = None
            steps = [s for s in STEPS if s != "describe" or describe]
            self.building = {"graph": plan["spec"].graph, "steps": steps, "step": steps[0], "running": True, "error": None}
        threading.Thread(target=self._build, args=(self.dsn, plan, describe), daemon=True).start()
        return self.state()

    def _build(self, dsn: str, plan: dict[str, Any], describe: bool) -> None:
        from .cli import _describe, apply, certify_first, load
        spec, now, ctx = plan["spec"], self.building, click.Context(click.Command("start"))

        def on_step(step: str) -> None:
            now["step"] = step
        try:
            _describe(spec, plan["tables"], dsn, plan["schema"], self.model, self.client if describe else None, False)
            on_step("propose")
            with db.connect(dsn) as conn:
                governance.install(conn)
            certify_first(dsn, spec, spec.approvers[0], on_step)
            on_step("apply")
            ctx.invoke(apply, dsn=dsn, graph=spec.graph)
            on_step("load")
            ctx.invoke(load, dsn=dsn, source=dsn, graph=spec.graph)
            self.data = Data(dsn, spec.graph, None, self.max_age)
        except Exception as e:  # whatever failed, the page says what and at which step
            now["error"] = self.clean(e, dsn)
        finally:
            now["running"] = False


def serve(app: Start, port: int = 8765, allowed_hosts: tuple[str, ...] = (), container: bool = False) -> ThreadingHTTPServer:
    """Listen on 127.0.0.1; in a container on every address, for a port published to the host's 127.0.0.1.
    Either way the browser must send a loopback Host and the session cookie."""
    for h in allowed_hosts:
        check_allowed_host(h)
    server = ThreadingHTTPServer(("0.0.0.0" if container else "127.0.0.1", port), BaseHTTPRequestHandler)
    port = server.server_address[1]
    app.cookie = f"governed_ontology_{port}"  # the ports of a host share their cookies
    server.RequestHandlerClass = make_handler(None, port, tuple(allowed_hosts), gate=app)
    return server
