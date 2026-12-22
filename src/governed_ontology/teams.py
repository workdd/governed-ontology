"""`governed-ontology start --tokens`: the app for a team, each person as their own database role.

One login serves everyone and holds nothing itself, as for `mcp --http`. A person signs in with their key from the same
token file and gets a session cookie; every connection for that session starts as their role, so PostgreSQL decides what
they see. Taking a key's line out of the file ends the sessions it opened. Sessions are kept in memory: after a restart
people sign in again. There is no connection form and nothing is built here.
"""

from __future__ import annotations

import hashlib
import secrets
import sys
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

import psycopg

from . import db, runs
from .dashboard import DashboardError, Data, check_allowed_host, make_handler
from .mcp_server import TokenFile, Tools, check_http_login, token_hash

SESSION_SECONDS = 12 * 3600
HEALTH_SECONDS = 5.0
CONNECT_TIMEOUT = 5
SIGN_IN_AGAIN = {"error": "Sign in with your key.", "sign_in": True}


def public_origin(url: str) -> tuple[str, bool]:
    """(the Host a browser sends for the URL, whether it is https)."""
    u = urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.path not in ("", "/") or u.query or u.username:
        raise ValueError(f"--public-url {url!r}: give scheme and host, such as https://graph.example.com")
    name = f"[{u.hostname}]" if ":" in u.hostname else u.hostname
    default = 443 if u.scheme == "https" else 80
    return (name if u.port in (None, default) else f"{name}:{u.port}"), u.scheme == "https"


class Team:
    """Who is signed in, and the graph as each of them sees it."""

    def __init__(self, dsn: str, graph: str, tokens: TokenFile, max_age: str | None = None, secure: bool = False):
        self.dsn, self.graph, self.tokens, self.max_age, self.secure = dsn, graph, tokens, max_age, secure
        self.cookie = "governed_ontology"
        self._sessions: dict[str, tuple[str, float]] = {}  # hash of the cookie: hash of the key, end
        self._people: dict[str, Data] = {}
        self._lock = threading.Lock()
        self._health = (0.0, False)
        self.questions: dict[str, Any] = {}
        self.actions = {"/api/login": self.sign_in, "/api/logout": self.sign_out}

    def check(self) -> None:
        """Refuse to serve with a login that could read on its own, or a store whose rights are not the person's."""
        roles = self.tokens.roles()
        if not roles:
            raise ValueError(f"{self.tokens.path} has no keys: make one with governed-ontology mcp-token --role NAME")
        with db.connect(self.dsn, connect_timeout=CONNECT_TIMEOUT) as conn:
            check_http_login(conn, roles)
            if conn.execute("SELECT to_regnamespace(quote_ident(%s))", (self.graph,)).fetchone()[0] is None:
                raise ValueError(f"there is no graph {self.graph} in this database")
        for role in roles:
            with Data(self.dsn, self.graph, person=role)._open():
                pass
        store = Tools(self.dsn, self.graph, role_of=lambda: roles[0]).store()
        if store not in ("age", "postgres"):
            raise ValueError(f"graph {self.graph} is in the {store} store: a team can be served from PostgreSQL only")

    # ---- who asks
    def _key_of(self, cookies: str) -> tuple[str, str] | None:
        """(hash of the cookie, role) of a session that has not ended and whose key is still in the file."""
        try:
            got = SimpleCookie(cookies).get(self.cookie)
        except CookieError:
            return None
        if got is None:
            return None
        sid = hashlib.sha256(got.value.encode()).hexdigest()
        with self._lock:
            key, end = self._sessions.get(sid, ("", 0.0))
        role = self.tokens.role_of_hash(key) if key and time.monotonic() < end else None
        return (sid, role) if role else None

    def admit(self, method: str, url, cookies: str) -> tuple[int, dict[str, Any], dict[str, str]] | None:
        """None when the request may go on. The app's own files hold no data, so only its questions need a session."""
        if not url.path.startswith("/api/") or url.path == "/api/login":
            return None
        try:
            return None if self._key_of(cookies) else (401, SIGN_IN_AGAIN, {})
        except (OSError, ValueError) as e:  # the token file is gone or broken: nobody gets in until it is mended
            print(f"token file: {e}", file=sys.stderr)
            return 503, {"error": "Keys cannot be checked right now. Tell whoever runs this server."}, {}

    def shown(self, cookies: str) -> Data | None:
        """The graph as the person of this session sees it. Looked up again here, so nothing is shown without one."""
        try:
            found = self._key_of(cookies)
        except (OSError, ValueError):
            return None
        if found is None:
            return None
        role = found[1]
        with self._lock:
            if role not in self._people:
                self._people[role] = Data(self.dsn, self.graph, None, self.max_age, person=role)
            return self._people[role]

    def mark(self, cookies: str) -> bytes:
        """What the page is told: whether to ask for a key."""
        return b'data-team="in"' if self.shown(cookies) else b'data-team="out"'

    def _set(self, value: str, seconds: int) -> dict[str, str]:
        secure = "; Secure" if self.secure else ""
        return {"Set-Cookie": f"{self.cookie}={value}; Path=/; Max-Age={seconds}; HttpOnly; SameSite=Lax{secure}"}

    def sign_in(self, body: dict, cookies: str) -> tuple[dict[str, Any], dict[str, str]]:
        key = str(body.get("key") or "").strip()
        try:
            role = self.tokens.role_for(key)
        except (OSError, ValueError) as e:
            print(f"token file: {e}", file=sys.stderr)
            raise DashboardError("Keys cannot be checked right now. Tell whoever runs this server.") from None
        if role is None:
            raise DashboardError("This key is not known here. Check that you copied all of it, or ask for a new one.")
        try:
            with db.connect(self.dsn, connect_timeout=CONNECT_TIMEOUT) as conn:
                check_http_login(conn, [role])  # a key added after the start, or a role that changed since
        except ValueError as e:
            print(f"sign-in as {role} refused: {e}", file=sys.stderr)
            raise DashboardError(f"The role {role} cannot be used here. Tell whoever runs this server.") from None
        value, now = secrets.token_urlsafe(32), time.monotonic()
        with self._lock:
            self._sessions = {s: v for s, v in self._sessions.items() if v[1] > now}
            self._sessions[hashlib.sha256(value.encode()).hexdigest()] = (token_hash(key), now + SESSION_SECONDS)
        return {"role": role}, self._set(value, SESSION_SECONDS)

    def sign_out(self, body: dict, cookies: str) -> tuple[dict[str, Any], dict[str, str]]:
        found = self._key_of(cookies)
        if found:
            with self._lock:
                self._sessions.pop(found[0], None)
        return {}, self._set("", 0)

    # ---- the server
    def clean(self, e: BaseException) -> str:
        """What a person is told of an unexpected error. How to reach the database is for the server's log."""
        if isinstance(e, psycopg.OperationalError):
            print(f"database: {runs.error_text(e)}", file=sys.stderr)
            return "The database cannot be reached right now."
        return f"the graph cannot be read: {runs.error_text(e)}"

    def healthy(self) -> bool:
        at, ok = self._health
        if time.monotonic() - at > HEALTH_SECONDS:
            try:
                with db.connect(self.dsn, connect_timeout=CONNECT_TIMEOUT) as conn:
                    conn.execute("SELECT 1")
                ok = True
            except psycopg.Error:
                ok = False
            self._health = (time.monotonic(), ok)
        return ok


def serve(team: Team, host: str = "127.0.0.1", port: int = 8765, public_url: str | None = None,
          allowed_hosts: tuple[str, ...] = ()) -> ThreadingHTTPServer:
    """Listen on host. Beyond this machine the browser must send the public URL's Host."""
    for h in allowed_hosts:
        check_allowed_host(h)
    public, team.secure = public_origin(public_url) if public_url else (None, False)
    if public is None and host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"--host {host} needs --public-url: the address people open, such as https://graph.example.com")
    server = ThreadingHTTPServer((host, port), BaseHTTPRequestHandler)
    port = server.server_address[1]
    team.cookie = f"governed_ontology_{port}"  # the ports of a host share their cookies
    server.RequestHandlerClass = make_handler(None, port, tuple(allowed_hosts), gate=team, public_host=public)
    return server
