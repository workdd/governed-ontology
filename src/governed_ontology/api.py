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
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from . import __version__, db
from .mcp_server import MAX_ROWS, ToolError, Tools

MAX_BODY = 1 << 20  # 1 MiB: a query or a spec, not a data upload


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
                     "description": "Read an Apache AGE graph as one database login; PostgreSQL enforces access."},
            "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
            "security": [{"bearer": []}], "paths": paths}


def make_handler(tools: Tools, token: str | None):
    spec = openapi(tools.allow_propose)

    class Handler(BaseHTTPRequestHandler):
        server_version = "governed-ontology"
        sys_version = ""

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

        def _body(self) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > MAX_BODY:
                raise ToolError(f"request body over {MAX_BODY} bytes")
            return self.rfile.read(n) if n else b""

        def _route(self, method: str) -> None:
            url = urlsplit(self.path)
            args = {k: v[-1] for k, v in parse_qs(url.query).items()}
            if url.path == "/healthz" and method == "GET":
                try:
                    with db.connect(tools.dsn) as conn:
                        conn.execute("SELECT 1")
                    return self._send(200, {"ok": True})
                except Exception:  # noqa: BLE001 - a health check says down, not why
                    return self._send(503, {"ok": False})
            if not self._authorized():
                return self._send(401, {"error": "missing or wrong bearer token"})
            routes = {
                ("GET", "/openapi.json"): lambda: spec,
                ("GET", "/v1/whoami"): tools.whoami,
                ("GET", "/v1/labels"): tools.labels,
                ("GET", "/v1/versions"): tools.versions,
                ("GET", "/v1/spec"): lambda: {"yaml": tools.spec(int(args["version"]) if "version" in args else None)},
                ("GET", "/v1/diff"): lambda: {"changes": tools.diff(int(args["from"]), int(args["to"]))},
                ("POST", "/v1/query"): self._query,
                ("POST", "/v1/propose"): lambda: {"result": tools.propose(self._body().decode())},
            }
            fn = routes.get((method, url.path))
            if fn is None:
                known = {p for _, p in routes}
                return self._send(405 if url.path in known else 404, {"error": "not found" if url.path not in known
                                                                       else f"{method} not allowed here"})
            try:
                self._send(200, fn())
            except ToolError as e:
                self._send(403 if str(e).startswith("permission denied") else 400, {"error": str(e)})
            except (KeyError, ValueError) as e:
                self._send(400, {"error": f"bad request: {e}"})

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

    class Server(ThreadingHTTPServer):
        address_family = socket.AF_INET6 if ":" in addr else socket.AF_INET
        daemon_threads = True

    return Server((addr, port), make_handler(Tools(dsn, graph, allow_propose), token))
