"""`governed-ontology start --tokens`: two people on one server, and nothing on it shows one the other's rows."""

import json
import re
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime

import psycopg
import pytest
from click.testing import CliRunner
from test_app import chromium, opened, running, settled  # noqa: F401  (chromium is a fixture)
from test_mcp import served as age_served  # noqa: F401  (fixture)
from test_mcp_http import with_gate
from test_postgres_store import served as plain_served  # noqa: F401  (fixture)

from governed_ontology import db, governance, loader, teams
from governed_ontology.cli import main
from governed_ontology.dashboard import HEADER, DashboardError, Data, as_role
from governed_ontology.mcp_server import TokenFile, token_hash

NINA, OLAF, SAM = "n" * 43, "o" * 43, "s" * 43
AT = "2026-02-01T00:00:00+00:00"
CYPHER = "MATCH (c:Customers) RETURN c.name"
SQL = "SELECT properties->>'name' AS name FROM \"Customers\""


@pytest.mark.parametrize("url, host, https", [
    ("https://graph.example.com", "graph.example.com", True), ("https://graph.example.com:443/", "graph.example.com", True),
    ("https://Graph.example.com:8443", "graph.example.com:8443", True), ("http://10.0.0.5:8765", "10.0.0.5:8765", False),
    ("http://graph.lan", "graph.lan", False), ("http://[fd00::1]:80", "[fd00::1]", False)])
def test_public_url_gives_the_host_a_browser_sends(url, host, https):
    assert teams.public_origin(url) == (host, https)


@pytest.mark.parametrize("url", ["graph.example.com", "ftp://graph.example.com", "https://graph.example.com/app", "https://"])
def test_a_public_url_that_no_browser_could_open_here_is_refused(url):
    with pytest.raises(ValueError, match="--public-url"):
        teams.public_origin(url)


def test_a_role_is_added_to_the_options_of_an_address():
    dsn = as_role("postgresql://gate@db:5432/app?options=-c%20work_mem%3D8MB", "p_nina")
    assert psycopg.conninfo.conninfo_to_dict(dsn)["options"] == "-c work_mem=8MB -c role=p_nina"


@pytest.mark.parametrize("args, why", [
    (["--host", "0.0.0.0"], "need --tokens"), (["--public-url", "https://x.example"], "need --tokens"),
    (["--tokens", "T"], "needs --dsn"), (["--tokens", "T", "--container"], "--host 0.0.0.0")])
def test_the_command_does_not_open_to_others_without_keys(tmp_path, monkeypatch, args, why):
    monkeypatch.delenv("ONTOLOGY_DSN", raising=False)
    (tmp_path / "T").write_text(f"p_nina {token_hash(NINA)}\n", encoding="utf-8")
    out = CliRunner().invoke(main, ["start", *(str(tmp_path / "T") if a == "T" else a for a in args)])
    assert out.exit_code == 2 and why in out.output


def test_beyond_this_machine_needs_the_address_people_open(tmp_path):
    (tmp_path / "T").write_text("", encoding="utf-8")
    team = teams.Team("postgresql://gate@db/app", "g", TokenFile(str(tmp_path / "T")))
    with pytest.raises(ValueError, match="--public-url"):
        teams.serve(team, "0.0.0.0", 0)
    with pytest.raises(ValueError, match="no keys"):
        team.check()


# ------------------------------------------------------------- with a database
@pytest.fixture(params=["age", "postgres"])
def shop(request, tmp_path):
    """The shop with people who share a login: nina sells in the north, sam in the south, olaf is in finance."""
    out = with_gate(request.getfixturevalue("age_served" if request.param == "age" else "plain_served"))
    tokens = tmp_path / "tokens"
    tokens.write_text(f"p_nina {token_hash(NINA)}\np_olaf {token_hash(OLAF)}\np_sam {token_hash(SAM)}\n", encoding="utf-8")
    with db.connect(out["admin"]) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'p_sam'").fetchone():  # roles outlive a test's database
            conn.execute("CREATE ROLE p_sam NOLOGIN IN ROLE sales, region_south")
        conn.execute("GRANT p_sam TO mcp_gate")
        conn.execute("UPDATE shop.customers SET name = 'Zed Secretson' WHERE id = 2")  # the south's: not nina's
        loader.load(conn, conn, governance.applied_spec(conn, "shopgraph"), datetime(2026, 3, 1, tzinfo=UTC))
    team = teams.Team(out["gate"], "shopgraph", TokenFile(str(tokens)))
    return {**out, "team": team, "tokens": tokens, "text": CYPHER if request.param == "age" else SQL}


class Browser:
    """One person's requests: keeps the cookie it is given."""

    def __init__(self, url, key=None):
        self.url, self.cookie, self.set = url.rstrip("/"), None, None
        if key:
            assert self("login", {"key": key})[0] == 200

    def __call__(self, path, body=None, header=True, host=None):
        path = path if path.startswith("/") else f"/api/{path}"
        headers = {k: v for k, v in (("Cookie", self.cookie), ("Host", host), (HEADER, "1" if header else None)) if v}
        req = urllib.request.Request(self.url + path, headers=headers, data=None if body is None else json.dumps(body).encode())
        try:
            res = urllib.request.urlopen(req, timeout=30)
        except urllib.error.HTTPError as e:
            res = e
        if res.headers["Set-Cookie"]:
            self.set = res.headers["Set-Cookie"]
            self.cookie = self.set.split(";")[0]
        text = res.read().decode()
        return res.status, json.loads(text) if res.headers["Content-Type"] == "application/json" else text


def questions(text, role=None):
    """Every question the page can ask, as (path, body)."""
    q = f"role={role}&" if role else ""
    run = {"label": "x", "role": role}
    return [(f"{p}{'&' if '?' in p else '?'}{q}", None) for p in (
        "session", "overview", f"overview?as_of={AT.replace('+', '%2B')}", "matrix", "matrix?audit=1", "versions",
        "diff?from=1&to=1", "history", "loads", "timeline", "activity", "changes?from=2026-02-01", "graph",
        "graph?labels=Customers,Payments",
        "graph?as_of=2026-02-02", "node?label=Customers&key=2", "node?label=Payments&key=1", "neighbours?label=Customers&key=2",
        "search?q=Zed", "search?q=2", "scenarios")] + [
        ("query", {"cypher": text, "columns": ["name"], "role": role}),
        ("compare", {"cypher": text, "columns": ["name"], "labels": ["Customers", "Payments"], "runs": [run]})]


@pytest.mark.integration
def test_nothing_shows_one_person_the_others_rows(shop):
    with running(teams.serve(shop["team"], port=0)) as url:
        nina, sam = Browser(url, NINA), Browser(url, SAM)
        everything = ""
        for path, body in questions(shop["text"]):
            code, out = nina(path, body)
            assert code in (200, 400), (path, out)
            assert "Secretson" not in json.dumps(out), path
            everything += json.dumps(sam(path, body)[1])
        assert "Secretson" in everything  # the same questions do show it to who may see it
        assert nina("session")[1]["login"] == "p_nina" and sam("session")[1]["login"] == "p_sam"
        # nobody but the person's own roles can be asked for, whatever the shared login may switch to
        for other in ("p_sam", "p_olaf", "region_south", "finance", "mcp_gate"):
            assert other not in nina("session")[1]["roles"]
            for path, body in questions(shop["text"], other):
                code, out = nina(path, body)
                assert "Secretson" not in json.dumps(out), (path, other)
                if path.split("?")[0] not in ("session", "matrix", "versions", "diff", "scenarios"):  # these take no role
                    assert code == 400 and f"may not view as {other}" in out["error"], (path, out)
            cells = nina(f"matrix?audit=1&roles={other},p_nina")[1]["rows"]
            assert cells[0]["can_view_as"] is False and set(cells[0]["cells"].values()) == {"n/a"}
            assert cells[1]["can_view_as"] is True and "n/a" not in cells[1]["cells"].values()
        become = "pg_catalog.set_config('role', 'p_sam', false)"
        for path, body in (("query", {"cypher": f"SELECT {become}"}), ("compare", {"cypher": f"RETURN {become}", "runs": [{}]})):
            assert "refused on a shared server" in json.dumps(nina(path, body)[1])
        assert "sales" in nina("session")[1]["roles"] and nina("overview?role=sales")[1]["viewing_as"] == "sales"


@pytest.mark.integration
def test_a_persons_page_is_what_their_own_login_would_show(shop):
    """The shared login adds nothing and takes nothing away."""
    with db.connect(shop["admin"]) as conn:
        conn.execute("ALTER ROLE p_nina LOGIN PASSWORD 'own'")
    try:
        own = Data(psycopg.conninfo.make_conninfo(shop["admin"], user="p_nina", password="own"), "shopgraph")
        shared = Data(shop["gate"], "shopgraph", person="p_nina")
        for ask in (Data.session, Data.overview, Data.matrix, Data.history, Data.graph_at, Data.timeline, Data.scenarios,
                    Data.loads, lambda d: d.changes("2026-02-01", "2026-03-02"),
                    lambda d: d.query(shop["text"], None, None, ["name"])):
            assert ask(own) == ask(shared)
    finally:
        with db.connect(shop["admin"]) as conn:
            conn.execute("ALTER ROLE p_nina NOLOGIN")


@pytest.mark.integration
def test_a_session_ends_with_its_key_and_cannot_be_had_without_one(shop, monkeypatch):
    with running(teams.serve(shop["team"], port=0)) as url:
        nobody = Browser(url)
        for path, body in questions(shop["text"]):
            assert nobody(path, body)[0] == 401, path
        assert nobody("login", {"key": "x" * 43})[0] == 400 and nobody.cookie is None
        assert nobody("login", {"key": NINA}, header=False)[0] == 403 and nobody.cookie is None  # another site's form
        assert 'data-team="out"' in nobody("/")[1]
        nina = Browser(url, NINA)
        assert re.fullmatch(r"governed_ontology_\d+=[\w-]{43}; Path=/; Max-Age=43200; HttpOnly; SameSite=Lax", nina.set)
        assert 'data-team="in"' in nina("/")[1] and NINA not in nina.cookie
        assert nina("session", header=False)[0] == 403 and nina("session", host="evil.example")[0] == 403
        for path in ("connect", "disconnect", "open", "preview", "build"):  # one person's actions are not here
            assert nina(path, {})[0] == 404
        assert nina("start")[0] == 404
        # signed out
        old = nina.cookie
        nina("logout", {})
        nina.cookie = old
        assert nina("session")[0] == 401
        # too old
        olaf = Browser(url, OLAF)
        now = time.monotonic()
        monkeypatch.setattr(teams.time, "monotonic", lambda: now + teams.SESSION_SECONDS + 1)
        assert olaf("session")[0] == 401
        monkeypatch.undo()
        # the key's line is gone; the other person stays
        nina, olaf = Browser(url, NINA), Browser(url, OLAF)
        shop["tokens"].write_text(f"p_olaf {token_hash(OLAF)}\n", encoding="utf-8")
        assert nina("session")[0] == 401 and olaf("session")[0] == 200
        shop["tokens"].write_text("broken line\n", encoding="utf-8")
        assert olaf("session")[0] == 503 and olaf("query", {"cypher": shop["text"]})[0] == 503


@pytest.mark.integration
def test_the_server_refuses_logins_and_roles_that_see_more_than_a_person(shop, monkeypatch):
    team = teams.Team(shop["admin"], "shopgraph", shop["team"].tokens)
    with pytest.raises(ValueError, match="superuser"):
        team.check()
    shop["team"].check()
    with pytest.raises(ValueError, match="no graph shopgrap in"):
        teams.Team(shop["gate"], "shopgrap", shop["team"].tokens).check()
    # a role that gains rights after the start: no new session, and the open ones stop
    with running(teams.serve(shop["team"], port=0)) as url, db.connect(shop["admin"]) as conn:
        nina = Browser(url, NINA)
        conn.execute("ALTER ROLE p_nina BYPASSRLS")
        try:
            assert Browser(url)("login", {"key": NINA})[0] == 400
            for path, body in questions(shop["text"]):
                code, out = nina(path, body)
                assert "Secretson" not in json.dumps(out), path
            assert nina("graph")[0] == 400
        finally:
            conn.execute("ALTER ROLE p_nina NOBYPASSRLS")
        assert nina("graph")[0] == 200
    # a proxy that drops the option which names the role
    monkeypatch.setattr("governed_ontology.dashboard.as_role", lambda dsn, role: dsn)
    with pytest.raises(DashboardError, match="p_nina alone"):
        Data(shop["gate"], "shopgraph", person="p_nina").session()


@pytest.mark.integration
def test_behind_a_public_address(shop):
    with running(teams.serve(shop["team"], "0.0.0.0", 0, "https://graph.example.com")) as url:
        url = url.replace("0.0.0.0", "127.0.0.1")
        nina = Browser(url)
        assert nina("login", {"key": NINA}, host="graph.example.com")[0] == 200 and nina.set.endswith("; Secure")
        assert nina("session", host="graph.example.com")[0] == 200
        assert Browser(url)("/healthz", header=False, host="10.1.2.3:8765") == (200, {"ok": True})
        assert Browser(url)("/", header=False, host="10.1.2.3:8765")[0] == 403


@pytest.mark.integration
def test_signing_in_and_out_in_a_browser(chromium, shop):  # noqa: F811
    with running(teams.serve(shop["team"], port=0)) as url, opened(chromium, url + "#explore") as page:
        page.fill("input[name=key]", NINA)
        page.keyboard.press("Enter")
        page.wait_for_selector("#graph-name")
        settled(page)
        assert "Signed in as p_nina" in page.inner_text("#top") and page.query_selector("#sign-out")
        assert "p_olaf" not in page.inner_text("#role") and "sales" in page.inner_text("#role")
        for view in ("compare", "changes", "access", "versions", "loads", "query", "explore"):
            page.click(f"#nav a[data-view={view}]")
            settled(page)
            assert "Secretson" not in page.content(), view
        shop["tokens"].write_text(f"p_olaf {token_hash(OLAF)}\n", encoding="utf-8")  # taken away while the page is open
    with running(teams.serve(shop["team"], port=0)) as url, opened(chromium, url) as page:
        page.fill("input[name=key]", OLAF)
        page.click("form button")
        page.wait_for_selector("#sign-out")
        settled(page)
        page.click("#sign-out")
        page.wait_for_selector("input[name=key]")
        assert page.query_selector("#graph-name") is None
