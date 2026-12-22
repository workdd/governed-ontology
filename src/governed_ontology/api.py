"""A read-only REST API over the graph, for services and agents that do not speak MCP.

It offers the MCP tools as JSON endpoints and, like the MCP server, logs in as one database
user and never changes role: PostgreSQL decides what every caller sees. Run one API per
audience, each with its own login role. Listening beyond loopback needs a bearer token.
"""

from __future__ import annotations

import hmac
import ipaddress
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg

from . import __version__, db
from .mcp_server import MAX_ROWS, ToolError, Tools, Unreachable

MAX_BODY = 1 << 20  # 1 MiB: a query or a spec, not a data upload
MAX_REQUESTS = 32  # requests served at once; more get 503 instead of a thread each
TIMEOUT = 10  # seconds one read from a connection may wait
REQUEST_DEADLINE = 30  # seconds a connection may take in all: a client sending a byte at a time is cut off
HEALTH_CONNECT_TIMEOUT = 3  # seconds a health check waits for the database
HEALTH_TTL = 5  # seconds a health answer is reused, so probes cannot open a connection each
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
POST_TYPES = {"/v1/query": ("application/json",), "/v1/sql": ("application/json",),
              "/v1/neighbors": ("application/json",), "/v1/metric": ("application/json",), "/v1/paths": ("application/json",),
              "/v1/propose": ("application/yaml", "application/x-yaml", "text/yaml")}


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def openapi(allow_propose: bool) -> dict[str, Any]:
    ok = {"200": {"description": "JSON"}, "400": {"description": "bad request"},
          "401": {"description": "missing or wrong bearer token"}, "403": {"description": "permission denied"}}
    q = {"type": "object", "required": ["cypher"], "properties": {
        "cypher": {"type": "string", "example": "MATCH (c:Customers) RETURN c.name"},
        "columns": {"type": "array", "items": {"type": "string"}, "description": "one name per RETURN item"},
        "as_of": {"type": "string", "description": "ISO date or timestamp: the graph as it was then"},
        "known_at": {"type": "string", "description": "what the graph held at that moment, before later loads"},
        "max_rows": {"type": "integer", "maximum": MAX_ROWS, "default": 200}}}
    paths: dict[str, Any] = {
        "/healthz": {"get": {"summary": "The database answers", "security": [], "responses": ok}},
        "/v1/whoami": {"get": {"summary": "The login role and the roles it belongs to", "responses": ok}},
        "/v1/labels": {"get": {"summary": "Labels this login may read, with their shape", "responses": ok}},
        "/v1/query": {"post": {"summary": "Run read-only Cypher as this login", "responses": ok,
                               "requestBody": {"required": True,
                                               "content": {"application/json": {"schema": q}}}}},
        "/v1/sql": {"post": {"summary": "Run one read-only SQL statement as this login (postgres store)",
                             "responses": ok, "requestBody": {"required": True, "content": {"application/json": {
                                 "schema": {"type": "object", "required": ["sql"], "properties": {
                                     "sql": {"type": "string", "example": "SELECT properties->>'name' FROM \"Customers\""},
                                     "as_of": q["properties"]["as_of"], "known_at": q["properties"]["known_at"],
                                     "max_rows": q["properties"]["max_rows"]}}}}}}},
        "/v1/neighbors": {"post": {"summary": "Edges at a vertex and their other ends (postgres store)",
                                   "responses": ok, "requestBody": {"required": True, "content": {"application/json": {
                                       "schema": {"type": "object", "required": ["vertex_id"], "properties": {
                                           "vertex_id": {"type": "integer"},
                                           "direction": {"enum": ["out", "in", "both"], "default": "both"},
                                           "edge_label": {"type": "string"},
                                           "as_of": q["properties"]["as_of"], "known_at": q["properties"]["known_at"],
                                           "limit": {"type": "integer", "default": 200}}}}}}}},
        "/v1/paths": {"post": {"summary": "Paths from a vertex along visible edges (postgres store)",
                               "responses": ok, "requestBody": {"required": True, "content": {"application/json": {
                                   "schema": {"type": "object", "required": ["start_id"], "properties": {
                                       "start_id": {"type": "integer"}, "end_id": {"type": "integer"},
                                       "max_hops": {"type": "integer", "minimum": 1, "maximum": 4, "default": 3},
                                       "direction": {"enum": ["out", "both"], "default": "out"},
                                       "as_of": q["properties"]["as_of"], "known_at": q["properties"]["known_at"],
                                       "limit": {"type": "integer", "default": 100},
                                       "max_expanded": {"type": "integer", "minimum": 1, "maximum": 1000000,
                                                        "default": 100000}}}}}}}},
        "/v1/terms": {"get": {"summary": "Business terms whose labels this login may all read", "responses": ok}},
        "/v1/definitions": {"get": {"summary": "Approved rules and metrics on labels this login may read",
                                    "responses": ok}},
        "/v1/metric": {"post": {"summary": "Compute an approved metric as this login, per group", "responses": ok,
                                "requestBody": {"required": True, "content": {"application/json": {"schema": {
                                    "type": "object", "required": ["name"], "properties": {
                                        "name": {"type": "string", "example": "paid_revenue"},
                                        "since": {"type": "string", "description": "ISO date: time_field >= since"},
                                        "until": {"type": "string", "description": "ISO date: time_field < until"},
                                        "as_of": q["properties"]["as_of"],
                                        "known_at": q["properties"]["known_at"]}}}}}}},
        "/v1/timeline": {"get": {
            "summary": "Instants that as_of can read again: loads, approved and applied versions, tags; newest first",
            "responses": ok, "parameters": [
                {"name": "since", "in": "query", "schema": {"type": "string"}},
                {"name": "until", "in": "query", "schema": {"type": "string"}},
                {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 100}}]}},
        "/v1/changes": {"get": {
            "summary": "Vertices and edges added, removed and changed between two instants", "responses": ok, "parameters": [
                {"name": "from", "in": "query", "required": True, "schema": {"type": "string"}},
                {"name": "to", "in": "query", "schema": {"type": "string"}, "description": "default: now"},
                {"name": "label", "in": "query", "schema": {"type": "string"}},
                {"name": "limit", "in": "query", "schema": {"type": "integer", "default": 200}}]}},
        "/v1/versions": {"get": {"summary": "Ontology versions with approvals", "responses": ok}},
        "/v1/spec": {"get": {"summary": "A spec version as YAML (default: the applied one)", "responses": ok,
                             "parameters": [{"name": "version", "in": "query", "schema": {"type": "integer"}}]}},
        "/v1/diff": {"get": {"summary": "Changes between two versions", "responses": ok, "parameters": [
            {"name": "from", "in": "query", "required": True, "schema": {"type": "integer"}},
            {"name": "to", "in": "query", "required": True, "schema": {"type": "integer"}}]}},
    }
    if allow_propose:
        paths["/v1/propose"] = {"post": {"summary": "Submit a spec (YAML) for review; a person approves",
                                         "responses": ok,
                                         "requestBody": {"content": {"application/yaml": {"schema": {"type": "string"}}}}}}
    return {"openapi": "3.1.0",
            "info": {"title": "governed-ontology", "version": __version__,
                     "description": "Read a governed graph (Apache AGE or plain PostgreSQL) as one database login; "
                                    "PostgreSQL enforces access."},
            "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
            "security": [{"bearer": []}], "paths": paths}


def make_handler(tools: Tools, token: str | None, port: int | None = None):
    spec = openapi(tools.allow_propose)
    health = {"at": 0.0, "ok": False}
    health_lock = threading.Lock()

    def healthy() -> bool:
        if time.monotonic() - health["at"] <= HEALTH_TTL:
            return health["ok"]
        if not health_lock.acquire(blocking=False):
            return health["ok"]  # another request is checking: answer with the last result, do not queue
        try:
            try:
                with db.connect(tools.dsn, connect_timeout=HEALTH_CONNECT_TIMEOUT) as conn:
                    conn.execute("SELECT 1")
                health["ok"] = True
            except Exception:  # a health check says down, not why
                health["ok"] = False
            health["at"] = time.monotonic()
            return health["ok"]
        finally:
            health_lock.release()

    class Handler(BaseHTTPRequestHandler):
        server_version = "governed-ontology"
        sys_version = ""
        timeout = TIMEOUT  # a connection that never finishes its request does not hold a thread forever

        def setup(self) -> None:
            super().setup()
            # the socket timeout bounds one read; this bounds the whole connection
            self._deadline = threading.Timer(REQUEST_DEADLINE, self._expire)
            self._deadline.daemon = True
            self._deadline.start()

        def _expire(self) -> None:
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        def finish(self) -> None:
            self._deadline.cancel()
            super().finish()

        def log_message(self, fmt: str, *args: Any) -> None:  # no request lines on stderr by default
            pass

        def _send(self, status: int, body: Any, ctype: str = "application/json") -> None:
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False, default=str).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def _authorized(self) -> bool:
            if token is None:
                return True
            got = self.headers.get("Authorization", "")
            return got.startswith("Bearer ") and hmac.compare_digest(got[7:].encode(), token.encode())

        def _host_ok(self) -> bool:
            """Without a token the API listens on loopback only; a browser page that rebinds its
            own name to 127.0.0.1 still sends that name as Host, so only loopback names pass."""
            if token is not None:
                return True
            host = self.headers.get("Host", "")
            name, _, p = host.rpartition(":") if not host.endswith("]") else (host, "", "")
            return name in LOOPBACK_HOSTS and (port is None or p == "" or p == str(port))

        def _body(self) -> bytes:
            raw = self.headers.get("Content-Length") or "0"
            if not raw.isdigit():
                raise ToolError("Content-Length must be a non-negative number")
            n = int(raw)
            if n > MAX_BODY:
                raise ToolError(f"request body over {MAX_BODY} bytes")
            return self.rfile.read(n) if n else b""

        def _route(self, method: str) -> None:
            url = urlsplit(self.path)
            args = {k: v[-1] for k, v in parse_qs(url.query).items()}
            if not self._host_ok():
                return self._send(403, {"error": "forbidden host"})
            if url.path == "/healthz" and method == "GET":
                ok = healthy()
                return self._send(200 if ok else 503, {"ok": ok})
            if not self._authorized():
                return self._send(401, {"error": "missing or wrong bearer token"})
            if method == "POST" and url.path in POST_TYPES:
                ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                if ctype not in POST_TYPES[url.path]:
                    # a cross-site form or text/plain POST cannot set these types without a preflight
                    return self._send(415, {"error": f"Content-Type must be {' or '.join(POST_TYPES[url.path])}"})
            routes = {
                ("GET", "/openapi.json"): lambda: spec,
                ("GET", "/v1/whoami"): tools.whoami,
                ("GET", "/v1/labels"): tools.labels,
                ("GET", "/v1/terms"): lambda: {"terms": tools.terms()},
                ("GET", "/v1/definitions"): tools.definitions,
                ("POST", "/v1/metric"): lambda: self._call(tools.metric, {"name"},
                                                           {"as_of", "known_at", "since", "until"}),
                ("GET", "/v1/timeline"): lambda: tools.timeline(args.get("since"), args.get("until"),
                                                                int(args.get("limit", 100))),
                ("GET", "/v1/changes"): lambda: tools.changes(args["from"], args.get("to"), args.get("label"),
                                                              int(args.get("limit", 200))),
                ("GET", "/v1/versions"): tools.versions,
                ("GET", "/v1/spec"): lambda: {"yaml": tools.spec(int(args["version"]) if "version" in args else None)},
                ("GET", "/v1/diff"): lambda: {"changes": tools.diff(int(args["from"]), int(args["to"]))},
                ("POST", "/v1/query"): self._query,
                ("POST", "/v1/sql"): lambda: self._call(tools.sql, {"sql"}, {"as_of", "known_at", "max_rows"}),
                ("POST", "/v1/neighbors"): lambda: self._call(tools.neighbors, {"vertex_id"},
                                                              {"direction", "edge_label", "as_of", "known_at", "limit"}),
                ("POST", "/v1/paths"): lambda: self._call(tools.paths, {"start_id"}, {"end_id", "max_hops", "direction",
                                                                                     "as_of", "known_at", "limit",
                                                                                     "max_expanded"}),
                ("POST", "/v1/propose"): lambda: {"result": tools.propose(self._body().decode())},
            }
            fn = routes.get((method, url.path))
            if fn is None:
                known = {p for _, p in routes}
                return self._send(405 if url.path in known else 404, {"error": "not found" if url.path not in known
                                                                       else f"{method} not allowed here"})
            try:
                self._send(200, fn())
            except Unreachable as e:
                self._send(503, {"error": str(e)})
            except ToolError as e:
                self._send(403 if str(e).startswith("permission denied") else 400, {"error": str(e)})
            except (KeyError, ValueError, TypeError) as e:
                self._send(400, {"error": f"bad request: {e}"})
            except psycopg.Error as e:
                self._send(400, {"error": f"database error: {e.diag.message_primary or type(e).__name__}"})

        def _json_body(self) -> dict[str, Any]:
            try:
                req = json.loads(self._body() or b"{}")
            except json.JSONDecodeError as e:
                raise ToolError(f"body is not JSON: {e.msg}") from e
            if not isinstance(req, dict):
                raise ToolError("body must be a JSON object")
            return req

        def _call(self, fn, required: set[str], optional: set[str]) -> Any:
            """A tool with the body's fields as arguments; never a role."""
            req = self._json_body()
            missing, unknown = required - set(req), set(req) - required - optional
            if missing:
                raise ToolError(f"body needs {sorted(missing)}")
            if unknown:
                raise ToolError(f"unknown fields: {sorted(unknown)}")
            for f in ("as_of", "known_at", "sql", "direction", "edge_label", "name", "since", "until"):
                if req.get(f) is not None and not isinstance(req[f], str):
                    raise ToolError(f"{f} must be a string")
            for f in ("vertex_id", "start_id", "end_id", "max_hops", "limit", "max_rows", "max_expanded"):
                if req.get(f) is not None and (not isinstance(req[f], int) or isinstance(req[f], bool)):
                    raise ToolError(f"{f} must be an integer")
            return fn(**req)

        def _query(self) -> dict[str, Any]:
            try:
                req = json.loads(self._body() or b"{}")
            except json.JSONDecodeError as e:
                raise ToolError(f"body is not JSON: {e.msg}") from e
            if not isinstance(req, dict) or not isinstance(req.get("cypher"), str):
                raise ToolError("body needs a cypher string")
            unknown = set(req) - {"cypher", "columns", "as_of", "known_at", "max_rows"}
            if unknown:
                raise ToolError(f"unknown fields: {sorted(unknown)}")
            cols = req.get("columns")
            if cols is not None and (not isinstance(cols, list) or not all(isinstance(c, str) for c in cols)):
                raise ToolError("columns must be a list of names")
            for f in ("as_of", "known_at"):
                if req.get(f) is not None and not isinstance(req[f], str):
                    raise ToolError(f"{f} must be an ISO 8601 string")
            if not isinstance(req.get("max_rows", 200), int) or isinstance(req.get("max_rows"), bool):
                raise ToolError("max_rows must be an integer")
            return tools.query(req["cypher"], req.get("columns"), req.get("as_of"), req.get("max_rows", 200),
                               known_at=req.get("known_at"))  # never a role: callers are this login

        def do_GET(self) -> None:  # noqa: N802
            self._route("GET")

        def do_POST(self) -> None:  # noqa: N802
            self._route("POST")

    return Handler


def serve(dsn: str, graph: str, host: str = "127.0.0.1", port: int = 8080, token: str | None = None,
          allow_propose: bool = False) -> ThreadingHTTPServer:
    if not is_loopback(host) and not token:
        raise ValueError(f"listening on {host} needs a bearer token: set GOVERNED_ONTOLOGY_API_TOKEN")
    if token is not None and len(token) < 16:
        raise ValueError("the API token must be at least 16 characters")
    addr = host.strip("[]")

    slots = threading.BoundedSemaphore(MAX_REQUESTS)

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in addr else socket.AF_INET
        daemon_threads = True

        def process_request(self, request, client_address):
            if not slots.acquire(blocking=False):  # busy: refuse at once rather than queue a thread
                try:
                    request.sendall(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
                finally:
                    self.shutdown_request(request)
                return
            super().process_request(request, client_address)

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                slots.release()

    tools = Tools(dsn, graph, allow_propose)
    server = Server((addr, port), make_handler(tools, token))
    # the Host check needs the port actually bound, known only now when port was 0
    server.RequestHandlerClass = make_handler(tools, token, server.server_address[1])
    return server
