"""The REST API answers as its one login and needs a token beyond loopback."""

import json
import threading
import urllib.error
import urllib.request

import pytest
from test_mcp import served  # noqa: F401  (fixture)

from governed_ontology import db
from governed_ontology.api import is_loopback, openapi, serve

TOKEN = "t0ken-for-tests-only"


def test_a_token_is_required_beyond_loopback():
    assert is_loopback("127.0.0.1") and is_loopback("localhost") and is_loopback("[::1]")
    assert not is_loopback("0.0.0.0") and not is_loopback("10.0.0.5")
    with pytest.raises(ValueError, match="needs a bearer token"):
        serve("postgresql://x", "shopgraph", host="0.0.0.0", port=0)
    with pytest.raises(ValueError, match="at least 16"):
        serve("postgresql://x", "shopgraph", port=0, token="short")
    assert "/v1/propose" not in openapi(False)["paths"] and "/v1/propose" in openapi(True)["paths"]


def _start(dsn, **kw):
    server = serve(dsn, "shopgraph", port=0, **kw)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def call(path, body=None, token=None, method=None, ctype="application/json", host=None):
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"))
        if data is not None and ctype:
            req.add_header("Content-Type", ctype)
        if host:
            req.add_header("Host", host)
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    return server, call


@pytest.mark.integration
def test_the_api_answers_as_its_login(served):  # noqa: F811
    server, call = _start(served["nina"], token=TOKEN)
    try:
        assert call("/healthz") == (200, {"ok": True})  # no token needed, and says nothing more
        assert call("/v1/whoami")[0] == 401 and call("/v1/whoami", token="wrong-token-of-length")[0] == 401
        status, me = call("/v1/whoami", token=TOKEN)
        assert status == 200 and me["user"] == "nina"
        labels = {l["label"] for l in call("/v1/labels", token=TOKEN)[1]}
        assert "Customers" in labels and "Payments" not in labels
        q = {"cypher": "MATCH (c:Customers) RETURN c.name", "columns": ["name"]}
        status, now = call("/v1/query", q, token=TOKEN)
        assert status == 200 and sorted(r["name"] for r in now["rows"]) == ["Ada L.", "Cyd"]
        _, jan = call("/v1/query", {**q, "as_of": "2026-01-15"}, token=TOKEN)
        assert sorted(r["name"] for r in jan["rows"]) == ["Ada", "Cyd"]
        assert call("/v1/query", {"cypher": "MATCH (p:Payments) RETURN p"}, token=TOKEN)[0] == 403
        assert call("/v1/query", {"cypher": "MATCH (n) DETACH DELETE n"}, token=TOKEN)[0] == 400
        assert call("/v1/query", {**q, "role": "finance"}, token=TOKEN)[0] == 400  # no view-as through the API
        assert call("/v1/query", b"not json", token=TOKEN)[0] == 400
        assert call("/v1/propose", b"graph: x", token=TOKEN, ctype="application/yaml")[0] == 400  # turned off
        assert call("/v1/query", q, token=TOKEN, ctype="text/plain")[0] == 415
        assert call("/v1/query", {**q, "columns": "abc"}, token=TOKEN)[0] == 400
        assert call("/v1/query", {**q, "max_rows": None}, token=TOKEN)[0] == 400
        assert call("/v1/query", {**q, "as_of": 5}, token=TOKEN)[0] == 400
        assert call("/v1/nothing", token=TOKEN)[0] == 404 and call("/v1/query", token=TOKEN)[0] == 405
        assert call("/openapi.json", token=TOKEN)[1]["info"]["title"] == "governed-ontology"
    finally:
        server.shutdown()


@pytest.mark.integration
def test_versions_spec_and_diff(served):  # noqa: F811
    server, call = _start(served["admin"])  # loopback without a token
    try:
        status, versions = call("/v1/versions")
        assert status == 200 and versions[0]["version"] == 1
        assert "graph: shopgraph" in call("/v1/spec")[1]["yaml"]
        assert call("/v1/diff?from=1&to=1")[1] == {"changes": ["no changes"]}
        assert call("/v1/diff?from=1")[0] == 400 and call("/v1/spec?version=9")[0] == 400
    finally:
        server.shutdown()


@pytest.mark.integration
def test_the_api_refuses_rebinding_hosts_and_bad_lengths(served):  # noqa: F811
    import socket
    server, call = _start(served["admin"])  # loopback, no token
    port = server.server_address[1]
    try:
        assert call("/v1/whoami", host=f"evil.example:{port}")[0] == 403
        assert call("/v1/whoami", host=f"localhost:{port}")[0] == 200
        assert call("/v1/whoami", host="127.0.0.1:1")[0] == 403
        with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
            s.sendall(f"POST /v1/query HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Type: application/json\r\n"
                      "Content-Length: -1\r\n\r\n".encode())
            assert b" 400 " in s.recv(4096).split(b"\r\n", 1)[0]
    finally:
        server.shutdown()


@pytest.mark.integration
def test_a_slow_client_is_cut_off_at_the_request_deadline(served, monkeypatch):  # noqa: F811
    import socket
    import time

    from governed_ontology import api
    monkeypatch.setattr(api, "REQUEST_DEADLINE", 1.5)
    monkeypatch.setattr(api, "TIMEOUT", 5)
    server, call = _start(served["admin"])
    port = server.server_address[1]
    try:
        began = time.monotonic()
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            closed = False
            for b in b"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1\r\n":  # one byte every 0.2 s, never finishing
                try:
                    s.sendall(bytes([b]))
                    if s.recv(1, socket.MSG_DONTWAIT) == b"":
                        closed = True
                        break
                except BlockingIOError:
                    pass
                except OSError:
                    closed = True
                    break
                time.sleep(0.2)
            assert closed
        assert time.monotonic() - began < 4  # the deadline, not one read timeout per byte
        assert call("/healthz")[0] == 200  # the server still answers
    finally:
        server.shutdown()


@pytest.mark.integration
def test_terms_endpoint(served):  # noqa: F811
    from test_mcp import check_meaning_follows_grants
    check_meaning_follows_grants(served)
    with db.connect(served["admin"]) as conn:
        conn.execute('GRANT SELECT ON shopgraph."Orders" TO sales')  # the check revoked it at its end
    server, call = _start(served["nina"], token=TOKEN)
    try:
        status, body = call("/v1/terms?x=1", token=TOKEN)
        assert status == 200 and [t["term"] for t in body["terms"]] == ["order_count"]
        labels = {l["label"]: l for l in call("/v1/labels", token=TOKEN)[1]}
        assert labels["Customers"]["description"] == "people who buy"
    finally:
        server.shutdown()
