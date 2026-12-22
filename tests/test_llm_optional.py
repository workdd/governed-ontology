"""A graph needs no LLM key: any OpenAI-compatible endpoint can draft descriptions, or the user's own agent proposes them."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import psycopg
import pytest
import yaml
from test_cli import run
from test_mcp import served  # noqa: F401  (fixture)

from governed_ontology import governance
from governed_ontology.judge import LLMCallError, OpenAIClient, pick_client
from governed_ontology.mcp_server import ToolError, Tools, build

SHAPES = {"labels": {"labels": [{"label": "Orders", "description": "One purchase.", "synonyms": ["sale"],
                                 "properties": [{"property": "quantity", "description": "How many were bought"}]}]},
          "terms": {"terms": []}, "rules": {"rules": [], "metrics": [], "derived": []}}


@pytest.fixture
def endpoint():
    """A chat completions server. .refuse makes it refuse response_format, .status answers every request with it."""
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # a followed redirect would arrive here
            server.calls.append({"path": self.path, "redirected": True})
            self.do_POST()

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or "{}")
            server.calls.append({"path": self.path, "key": self.headers.get("Authorization"), "body": body})
            if server.status or (server.refuse and "response_format" in body):
                self.send_response(server.status or 400)
                self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            schema = json.loads(body["messages"][0]["content"].split("JSON schema:\n")[1])
            text = json.dumps(SHAPES[next(k for k in SHAPES if k in schema["properties"])])
            if server.refuse:
                text = f"<think>{{hm}}</think>Here it is:\n```json\n{text}\n```"
            out = json.dumps({"model": "small-1", "choices": [{"finish_reason": server.finish, "message": {"content": text}}]})
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out.encode())
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.calls, server.refuse, server.status, server.finish = [], False, None, "stop"
    server.url = f"http://127.0.0.1:{server.server_address[1]}/v1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def no_llm(monkeypatch, tmp_path):
    """No key, no login, no endpoint."""
    import os
    for k in [k for k in os.environ if k.startswith(("ANTHROPIC", "ONTOLOGY_LLM", "GOVERNED_ONTOLOGY_LLM"))]:
        monkeypatch.delenv(k)
    monkeypatch.setenv("HOME", str(tmp_path))


def ask(client):
    out = client.beta.messages.create(model="ignored", system="S", messages=[{"role": "user", "content": "U"}], max_tokens=1,
                                      output_config={"effort": "low", "format": {"schema": {"properties": {"labels": {}}}}})
    return out, json.loads(out.content[0].text or "null")


def test_the_endpoint_gets_the_prompt_the_schema_and_the_key(endpoint):
    out, answer = ask(OpenAIClient(endpoint.url, "small", "k-1"))
    assert answer == SHAPES["labels"] and out.model == "small-1" and out.stop_reason == "end_turn"
    call, = endpoint.calls
    assert call["path"] == "/v1/chat/completions" and call["key"] == "Bearer k-1" and call["body"]["model"] == "small"
    assert call["body"]["response_format"]["json_schema"]["strict"] and call["body"]["messages"][1]["content"] == "U"
    ask(OpenAIClient(endpoint.url + "/chat/completions", "small"))  # the full URL works too, and a key is optional
    assert endpoint.calls[1]["path"] == "/v1/chat/completions" and endpoint.calls[1]["key"] is None


def test_an_endpoint_without_response_format_is_asked_again_in_words(endpoint):
    endpoint.refuse = True
    client = OpenAIClient(endpoint.url, "small")
    assert ask(client)[1] == SHAPES["labels"] and ask(client)[1] == SHAPES["labels"]
    assert ["response_format" in c["body"] for c in endpoint.calls] == [True, False, False]


def test_a_failing_endpoint_says_what_happened_and_never_shows_the_key(endpoint):
    for status in (401, 500, 302):  # a redirect is not followed: it would carry the key along
        endpoint.status = status
        with pytest.raises(LLMCallError, match=str(status)) as e:
            ask(OpenAIClient(endpoint.url, "small", "k-secret"))
        assert "k-secret" not in str(e.value)
    assert not any(c.get("redirected") for c in endpoint.calls)
    endpoint.status, endpoint.finish = None, "length"
    assert ask(OpenAIClient(endpoint.url, "small"))[0].stop_reason == "max_tokens"
    with pytest.raises(LLMCallError, match="gave no answer"):
        ask(OpenAIClient("http://127.0.0.1:1/v1", "small"))
    with pytest.raises(RuntimeError, match="http"):
        OpenAIClient("file:///etc/passwd", "small")


def test_the_endpoint_comes_before_claude_and_no_key_means_no_llm(monkeypatch, no_llm):
    assert pick_client() is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert type(pick_client()).__name__ == "Anthropic"
    assert isinstance(pick_client("http://localhost:1/v1", None, "m"), OpenAIClient)


@pytest.mark.integration
def test_quickstart_without_a_key_builds_the_graph_and_says_how_to_describe_it(database, tmp_path, no_llm):
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("COMMENT ON COLUMN shop.customers.name IS 'full name'")
    spec = tmp_path / "q.yaml"
    out = run("quickstart", "--dsn", database, "--schema", "shop", "--graph", "nokey", "-o", str(spec)).output
    assert len([line for line in out.splitlines() if "no LLM is configured" in line]) == 1
    assert "nokey is ready" in out and "--graph nokey --allow-propose" in out
    assert "In Claude Code, ask: fill in the descriptions for nokey" in out
    labels = yaml.safe_load(spec.read_text(encoding="utf-8"))["labels"]
    assert labels["Customers"]["meaning"] == {"properties": {"name": "full name"}, "by": "comment"}


@pytest.mark.integration
def test_quickstart_describes_with_an_endpoint(database, tmp_path, no_llm, endpoint, monkeypatch):
    monkeypatch.setenv("ONTOLOGY_LLM_ENDPOINT", endpoint.url)
    args = ["quickstart", "--dsn", database, "--schema", "shop", "--graph", "epgraph", "-o", str(tmp_path / "e.yaml")]
    assert "ONTOLOGY_LLM_MODEL" in run(*args, ok=False).output
    monkeypatch.setenv("ONTOLOGY_LLM_MODEL", "small")
    monkeypatch.setenv("ONTOLOGY_LLM_API_KEY", "k-secret")
    out = run(*args).output
    m = yaml.safe_load((tmp_path / "e.yaml").read_text(encoding="utf-8"))["labels"]["Orders"]["meaning"]
    assert m["description"] == "One purchase." and m["by"] == "llm:small-1"
    assert "k-secret" not in out and {c["key"] for c in endpoint.calls} == {"Bearer k-secret"}


# ---- the user's own agent --------------------------------------------
def fill(text="A person who buys.", **more):
    return [{"label": "Customers", "description": text, "properties": {"name": "What they are called"}, **more}]


@pytest.mark.integration
def test_an_agent_proposes_descriptions_and_an_approver_decides(served):  # noqa: F811
    nina = Tools(served["nina"], "shopgraph", allow_propose=True)
    before = {l["label"]: l for l in nina.labels()}
    found = nina.missing_descriptions()
    lacks = {l["label"]: l["missing"] for l in found["labels"]}
    assert lacks["Customers"]["description"] and "name" in lacks["Customers"]["properties"]
    assert set(lacks) == set(before) and "Payments" not in lacks and "awaiting_approval" not in found
    said = nina.propose_descriptions(fill(synonyms=["buyer"]))
    assert "v2" in said and "ontology approve --graph shopgraph --version 2" in said
    assert "load --graph shopgraph" in said and "stale" in said  # until the load, status fails
    # proposed is all it is: the graph's readers see no change, and its proposer cannot read the spec
    assert {l["label"]: l for l in nina.labels()} == before and nina.missing_descriptions()["awaiting_approval"] == 2
    assert nina.versions() == []
    with pytest.raises(ToolError, match="may read"):
        nina.spec(2)
    with psycopg.connect(served["admin"], autocommit=True) as c:
        assert governance.applied_version(c, "shopgraph") == 1
        v2, v1 = governance.get_spec(c, "shopgraph", 2), governance.get_spec(c, "shopgraph", 1)
        m = v2.labels["Customers"].meaning
        assert (m.description, m.synonyms, m.by) == ("A person who buys.", ["buyer"], "agent:nina")
        assert {**v2.to_dict(), "version": 1, "labels": None} == {**v1.to_dict(), "labels": None}
        changed = {n for n in v1.labels if v1.labels[n].to_dict() != v2.labels[n].to_dict()}
        assert changed == {"Customers"} and v2.labels["Customers"].readers == v1.labels["Customers"].readers
        assert governance.versions(c, "shopgraph")[1]["proposed_by"] == "nina"
        c.execute("SET ROLE reviewer")
        assert governance.approve(c, "shopgraph", 2) == "certified"
    assert "applied shopgraph v2" in run("apply", "--dsn", served["admin"], "--graph", "shopgraph").output
    now = {l["label"]: l for l in nina.labels()}["Customers"]
    assert now["description"] == "A person who buys." and "name" not in str(nina.missing_descriptions()["labels"][0]["missing"])
    # approved text stays: a second proposal cannot replace it
    with pytest.raises(ToolError, match="already have text"):
        nina.propose_descriptions(fill("Something else."))


@pytest.mark.integration
def test_a_proposal_stays_within_what_the_role_reads(served):  # noqa: F811
    nina = Tools(served["nina"], "shopgraph", allow_propose=True)
    for labels, why in (([{"label": "Payments", "description": "Money."}], "no label Payments that this role may read"),
                        ([{"label": "Nothing", "description": "x"}], "no label Nothing"),
                        ([{"label": "Customers", "properties": {"salary": "x"}}], "no property salary"),
                        (fill("Someone with payments to make."), "names another label"),
                        (fill("Buyer of Orders."), "names another label"),
                        (fill(by="human"), "records who"), (fill(readers=["public"]), "may only hold"),
                        (fill() + fill(), "once"), ([], "nothing to propose")):
        with pytest.raises(ToolError, match=why):
            nina.propose_descriptions(labels)
    with pytest.raises(ToolError, match="turned off"):
        Tools(served["nina"], "shopgraph").propose_descriptions(fill())
    with psycopg.connect(served["nina"], autocommit=True) as c:
        with pytest.raises(psycopg.errors.RaiseException, match="cannot act as"):
            c.execute("SELECT governed_ontology.propose_meaning_for('shopgraph', '{}', 'finance')")
        # the mark that names another proposer is the owner's: from anyone else it is dropped
        c.execute("INSERT INTO governed_ontology.ontology_version (graph, version, spec, proposed_by, meaning_only) "
                  "VALUES ('shopgraph', 2, '{\"graph\": \"shopgraph\", \"version\": 2}', 'olaf', true)")
        assert c.execute("SELECT proposed_by, meaning_only FROM governed_ontology.ontology_version "
                         "WHERE version = 2").fetchone() == ("nina", False)


@pytest.mark.integration
def test_whoever_proposed_descriptions_cannot_approve_them(served):  # noqa: F811
    with psycopg.connect(served["admin"], autocommit=True) as c:
        c.execute("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'judy') THEN "
                  "CREATE ROLE judy LOGIN PASSWORD 'judy' IN ROLE sales, region_north, ontology_owner; END IF; END $$")
    judy = Tools(served["nina"].replace("nina:nina", "judy:judy"), "shopgraph", allow_propose=True)
    judy.propose_descriptions(fill())
    with psycopg.connect(judy.dsn, autocommit=True) as c, pytest.raises(governance.GovernanceError, match="cannot approve"):
        governance.approve(c, "shopgraph", 2)
    assert judy.spec(2)  # an approver reads any version, this one too


@pytest.mark.integration
def test_the_server_offers_the_tools_and_a_prompt(served):  # noqa: F811
    async def offered(server):
        return ({t.name: t for t in await server.list_tools()}, [p.name for p in await server.list_prompts()])
    tools, prompts = asyncio.run(offered(build(served["nina"], "shopgraph")))
    assert tools["missing_descriptions"].annotations.read_only_hint and "propose_descriptions" not in tools and not prompts
    tools, prompts = asyncio.run(offered(build(served["nina"], "shopgraph", allow_propose=True)))
    assert "propose_descriptions" in tools and prompts == ["fill_in_descriptions"] and not {"approve", "apply"} & set(tools)
