"""The REST API answers as its one login and needs a token beyond loopback."""

import json
import threading
import urllib.error
import urllib.request

import pytest
from test_mcp import served  # noqa: F401  (fixture)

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

    def call(path, body=None, token=None, method=None):
        data = json.dumps(body).encode() if isinstance(body, dict) else body
        req = urllib.request.Request(base + path, data=data, method=method or ("POST" if data is not None else "GET"))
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
        assert call("/v1/propose", b"graph: x", token=TOKEN)[0] == 400  # turned off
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
