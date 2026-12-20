"""One MCP server over HTTP for many people: each bearer token acts as its own database role."""

import asyncio
import hashlib
import os
import socket
import threading
import time

import psycopg
import pytest
from click.testing import CliRunner
from test_mcp import names, served  # noqa: F401  (fixture)

from governed_ontology.cli import main
from governed_ontology.mcp_server import TokenFile, ToolError, Tools, build, check_http_login


def test_mcp_token_prints_a_token_and_appends_only_its_hash(tmp_path):
    f = tmp_path / "tokens"
    out = CliRunner().invoke(main, ["mcp-token", "--role", "p_nina", "--tokens", str(f)])
    assert out.exit_code == 0, out.output
    token = out.output.strip().splitlines()[-1]
    assert len(token) >= 40
    line = f.read_text(encoding="utf-8").strip()
    assert line == f"p_nina {hashlib.sha256(token.encode()).hexdigest()}" and token not in f.read_text(encoding="utf-8")
    if os.name == "posix":
        assert os.stat(f).st_mode & 0o077 == 0  # owner only


def test_token_file_maps_tokens_to_roles_and_follows_edits(tmp_path):
    f = tmp_path / "tokens"
    h = lambda t: hashlib.sha256(t.encode()).hexdigest()  # noqa: E731
    f.write_text(f"# who\np_nina {h('a' * 43)}\n\np_olaf {h('b' * 43)}\n", encoding="utf-8")
    tf = TokenFile(str(f))
    assert tf.role_for("a" * 43) == "p_nina" and tf.role_for("b" * 43) == "p_olaf"
    assert tf.role_for("c" * 43) is None and tf.role_for("") is None
    assert tf.roles() == ["p_nina", "p_olaf"]
    time.sleep(0.01)
    f.write_text(f"p_olaf {h('b' * 43)}\n", encoding="utf-8")  # nina's token removed: refused without a restart
    os.utime(f, (time.time() + 5, time.time() + 5))
    assert tf.role_for("a" * 43) is None and tf.role_for("b" * 43) == "p_olaf"


@pytest.mark.parametrize("line", ["p_nina", "p-nina " + "0" * 64, "p_nina abc", "p_nina " + "g" * 64])
def test_token_file_refuses_malformed_lines(tmp_path, line):
    f = tmp_path / "tokens"
    f.write_text(line + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="line 1"):
        TokenFile(str(f))


@pytest.fixture
def gate(served):  # noqa: F811
    """A NOINHERIT login that holds no grant itself and may switch to two people's roles."""
    with psycopg.connect(served["admin"], autocommit=True) as c:
        c.execute("""DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'p_nina') THEN
              CREATE ROLE p_nina NOLOGIN IN ROLE sales, region_north; END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'p_olaf') THEN
              CREATE ROLE p_olaf NOLOGIN IN ROLE finance; END IF;
            IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_gate') THEN
              CREATE ROLE mcp_gate LOGIN NOINHERIT PASSWORD 'gate'; END IF; END $$""")
        c.execute("GRANT p_nina, p_olaf TO mcp_gate")
    host = served["admin"].split("@", 1)[1]
    return {**served, "gate": f"postgresql://mcp_gate:gate@{host}"}


@pytest.mark.integration
def test_each_request_reads_as_its_role(gate):
    who = {"role": "p_nina"}
    t = Tools(gate["gate"], "shopgraph", role_of=lambda: who["role"])
    assert t.whoami()["user"] == "p_nina"
    assert names(t) == ["Ada L.", "Cyd"]
    assert "Payments" not in {l["label"] for l in t.labels()}
    who["role"] = "p_olaf"
    assert t.whoami()["user"] == "p_olaf" and "Payments" in {l["label"] for l in t.labels()}
    who["role"] = None
    with pytest.raises(ToolError, match="no authenticated role"):
        t.whoami()


@pytest.mark.integration
@pytest.mark.parametrize("cypher", [
    "MATCH (c:Customers) RETURN pg_catalog.set_config('role', 'p_olaf', true)",
    "MATCH (c:Customers) WHERE c.name = U&'\\0041da' RETURN c",
])
def test_role_switching_text_is_refused_per_request(gate, cypher):
    t = Tools(gate["gate"], "shopgraph", role_of=lambda: "p_nina")
    with pytest.raises(ToolError, match="set_config"):
        t.query(cypher)


@pytest.mark.integration
def test_http_login_must_hold_nothing_itself(gate):
    with psycopg.connect(gate["gate"], autocommit=True) as c:
        check_http_login(c, ["p_nina", "p_olaf"])
        with pytest.raises(ValueError, match="cannot switch to role sales_north"):
            check_http_login(c, ["sales_north"])
    with psycopg.connect(gate["admin"], autocommit=True) as c:
        with pytest.raises(ValueError, match="superuser"):
            check_http_login(c, ["p_nina"])
        c.execute("ALTER ROLE mcp_gate INHERIT")
    try:
        with psycopg.connect(gate["gate"], autocommit=True) as c, pytest.raises(ValueError, match="NOINHERIT"):
            check_http_login(c, ["p_nina"])
    finally:
        with psycopg.connect(gate["admin"], autocommit=True) as c:
            c.execute("ALTER ROLE mcp_gate NOINHERIT")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.integration
def test_http_end_to_end(gate, tmp_path):
    import httpx2
    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    tokens = tmp_path / "tokens"
    toks = {}
    for role in ("p_nina", "p_olaf"):
        out = CliRunner().invoke(main, ["mcp-token", "--role", role, "--tokens", str(tokens)])
        toks[role] = out.output.strip().splitlines()[-1]
    port = _free_port()
    url = f"http://127.0.0.1:{port}"
    server = build(gate["gate"], "shopgraph", tokens=TokenFile(str(tokens)), public_url=url)
    app = server.streamable_http_app()
    uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    th = threading.Thread(target=uv.run, daemon=True)
    th.start()
    for _ in range(100):
        if uv.started:
            break
        time.sleep(0.05)

    async def call(token):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx2.AsyncClient(headers=headers) as http, \
                streamable_http_client(f"{url}/mcp", http_client=http) as (read, write), \
                ClientSession(read, write) as session:
            await session.initialize()
            me = await session.call_tool("whoami", {})
            rows = await session.call_tool("query", {"cypher": "MATCH (c:Customers) RETURN c.name"})
            pay = await session.call_tool("query", {"cypher": "MATCH (p:Payments) RETURN p"})
            return [" ".join(c.text for c in r.content) for r in (me, rows, pay)], pay.is_error

    try:
        (me, rows, pay), denied = asyncio.run(call(toks["p_nina"]))
        assert '"p_nina"' in me and "Cyd" in rows and "Brook" not in rows and denied
        (me, rows, pay), denied = asyncio.run(call(toks["p_olaf"]))
        assert '"p_olaf"' in me and not denied
        r = httpx2.post(f"{url}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"})
        assert r.status_code == 401
        r = httpx2.post(f"{url}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
                        headers={"Authorization": "Bearer " + "x" * 43})
        assert r.status_code == 401
    finally:
        uv.should_exit = True
        th.join(5)
