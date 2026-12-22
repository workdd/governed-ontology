"""`governed-ontology start`: only the browser with the link gets in, a password goes nowhere, and Build does what it showed."""

import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from test_app import chromium, opened, running, settled  # noqa: F401  (chromium is a fixture)

from governed_ontology import db
from governed_ontology.dashboard import HEADER
from governed_ontology.start import Start, serve

pytestmark = pytest.mark.integration
SECRET = "s3cret-pass-word"
TABLES = """
CREATE SCHEMA clinic AUTHORIZATION start_maker;
SET ROLE start_maker;
CREATE TABLE clinic.owners (id int PRIMARY KEY, name text, city text);
CREATE TABLE clinic.pets (id int PRIMARY KEY, name text, owner_id int REFERENCES clinic.owners);
CREATE TABLE clinic.invoices (id int PRIMARY KEY, pet_id int REFERENCES clinic.pets, cents int);
INSERT INTO clinic.owners VALUES (1, 'Ada', 'Oslo'), (2, 'Ben', 'Rome');
INSERT INTO clinic.pets VALUES (1, 'Rex', 1), (2, 'Tom', 2), (3, 'Kit', 2);
INSERT INTO clinic.invoices VALUES (1, 1, 4500), (2, 3, 900);
GRANT USAGE ON SCHEMA clinic TO start_desk, start_books, start_lee, start_kim, start_maker;
GRANT SELECT ON clinic.owners, clinic.pets TO start_desk;
GRANT SELECT ON ALL TABLES IN SCHEMA clinic TO start_books;
RESET ROLE;
"""


def with_schema(dsn):
    """The clinic's tables, and logins: lee reads owners and pets, kim everything and may not build, the owner may."""
    with db.connect(dsn) as conn:
        before = {r for r, in conn.execute("SELECT rolname FROM pg_roles")}
        conn.execute(f"""CREATE ROLE start_desk; CREATE ROLE start_books;
            CREATE ROLE start_lee LOGIN PASSWORD '{SECRET}' IN ROLE start_desk;
            CREATE ROLE start_kim LOGIN PASSWORD '{SECRET}' IN ROLE start_books;
            CREATE ROLE start_boss SUPERUSER LOGIN PASSWORD '{SECRET}';
            CREATE ROLE start_maker CREATEROLE LOGIN PASSWORD '{SECRET}'""")
        conn.execute(TABLES)
        conn.execute(f'GRANT CREATE ON DATABASE "{conn.info.dbname}" TO start_maker')
    yield dsn
    with db.connect(dsn) as conn:
        me = conn.execute("SELECT current_user").fetchone()[0]
        for r, in conn.execute("SELECT rolname FROM pg_roles WHERE rolname <> ALL (%s)", (list(before),)).fetchall():
            conn.execute(f'REASSIGN OWNED BY "{r}" TO "{me}"; DROP OWNED BY "{r}" CASCADE; DROP ROLE "{r}"')


@pytest.fixture
def clinic(plain_database):
    yield from with_schema(plain_database)


@pytest.fixture
def age_clinic(database):
    yield from with_schema(database)


def as_login(dsn, user):
    return make_conninfo(dsn, user=user, password=SECRET)


def request(url, body=None, cookie=None, host=None, header=True):
    """(status, text, headers); text is parsed when it is JSON."""
    headers = {k: v for k, v in (("Cookie", cookie), ("Host", host), (HEADER, "1" if header else None)) if v}
    req = urllib.request.Request(url, headers=headers, data=None if body is None else json.dumps(body).encode())
    try:
        res = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as e:
        res = e
    text = res.read().decode()
    return res.status, json.loads(text) if res.headers["Content-Type"] == "application/json" else text, res.headers


def enter(app, url):
    """Use the link; the cookie to send from then on."""
    status, _, headers = request(app.link(url.split("/")[2]), header=False)
    assert status == 200
    return headers["Set-Cookie"].split(";")[0]


def built(url, cookie):
    for _ in range(200):
        at = request(f"{url}api/start", cookie=cookie)[1]
        if not at["build"]["running"]:
            return at
        time.sleep(0.1)
    raise AssertionError(at)


def test_only_the_browser_that_used_the_link_gets_in(clinic):
    app = Start()
    app.begin(clinic)
    with running(serve(app, 0)) as url:
        host = url.split("/")[2]
        for path in ("", "app/app.js", "api/start", "api/session", f"enter?key={app.link_key[:-1]}", "enter", "enter?key=%ff"):
            status, text, headers = request(url + path)
            assert status == 403 and "Open the link" in text and "Set-Cookie" not in headers
        assert request(f"{url}api/connect", {"host": "x"})[0] == 403
        link = app.link(host)
        assert request(link, host="evil.example")[0] == 403 and app.link_key  # a wrong Host does not use the link up
        status, text, headers = request(link, header=False)
        shape = rf"governed_ontology_{host.split(':')[1]}=\S{{40,}}; Path=/; HttpOnly; SameSite=Strict"
        assert status == 200 and re.fullmatch(shape, headers["Set-Cookie"])
        assert headers["Referrer-Policy"] == "no-referrer" and app.session not in text
        cookie = headers["Set-Cookie"].split(";")[0]
        assert request(link)[0] == 403  # it worked once
        assert request(url, cookie=cookie)[0] == 200 and 'data-start="1"' in request(url, cookie=cookie)[1]
        assert request(f"{url}api/start", cookie=cookie)[1]["connected"]
        assert request(f"{url}api/start", cookie=cookie, host="evil.example")[0] == 403
        assert request(f"{url}api/start", cookie=cookie, header=False)[0] == 403
        assert request(f"{url}api/disconnect", {}, cookie=cookie, header=False)[0] == 403
        assert request(f"{url}api/start", cookie=cookie[:-1])[0] == 403
        assert request(f"{url}api/overview", cookie=cookie)[:2] == (400, {"error": "No graph is open."})


def test_a_password_is_never_repeated(clinic, capfd):
    app, good = Start(), conninfo_to_dict(as_login(clinic, "start_lee"))
    form = {"host": good["host"], "port": good["port"], "database": good["dbname"], "user": "start_lee"}
    seen = []
    with running(serve(app, 0)) as url:
        cookie = enter(app, url)

        def connect(**change):
            status, out, headers = request(f"{url}api/connect", form | change, cookie=cookie)
            seen.append(json.dumps(out) + str(headers))
            return status, out
        assert connect(password=f"{SECRET}-wrong")[0] == 400 and "password authentication failed" in seen[-1]
        assert connect(host=f"postgresql://start_lee:{SECRET}@127.0.0.1:1/x", port="")[0] == 400
        assert connect(host=f"postgresql://start_lee:{SECRET}@[bad/x")[0] == 400
        assert connect(host=f"password={SECRET} what=ever")[0] == 400
        assert connect(host=f"mysql://root:{SECRET}@h/x")[0] == 400
        status, out = connect(password=SECRET)
        assert status == 200 and out["where"]["user"] == "start_lee" and out["graphs"] == []
        assert {"schema": "clinic", "tables": 2} in out["schemas"]  # not the table lee may not read
        whole = f"postgresql://start_kim:{SECRET}@{good['host']}:{good['port']}/{good['dbname']}"
        status, out = connect(host=whole, port="", database="", user="")
        assert status == 200 and out["where"]["user"] == "start_kim"
        seen.append(request(f"{url}api/start", cookie=cookie)[1])
        assert request(f"{url}api/disconnect", {}, cookie=cookie)[1]["connected"] is False and app.dsn is None
    assert SECRET not in json.dumps(seen) + "".join(capfd.readouterr())


@pytest.mark.parametrize("where", ["clinic", "age_clinic"])
def test_build_makes_what_the_preview_showed_and_nothing_before(request, where):
    dsn = request.getfixturevalue(where)
    app = Start()
    app.begin(as_login(dsn, "start_boss"))
    plan = app.preview({"schema": "clinic", "graph": "clinic_graph"})
    assert {p["role"]: p["logins"] for p in plan["people"]} == {"start_books": ["start_kim"], "start_desk": ["start_lee"]}
    readers = {l["label"]: l["readers"] for l in plan["labels"]}
    assert readers["Invoices"] == ["start_books"] and readers["Pets"] == ["start_books", "start_desk"]
    with db.connect(dsn) as conn:
        assert conn.execute("SELECT to_regnamespace('governed_ontology'), to_regnamespace('clinic_graph'), "
                            "to_regrole('clinic_graph_approver')").fetchone() == (None, None, None)
    app.preview({"schema": "clinic", "graph": "other_graph"})
    with pytest.raises(ValueError, match="preview again"):
        app.build({"id": plan["id"]})  # another preview came after it
    now = app.preview({"schema": "clinic", "graph": "clinic_graph"})
    app.build({"id": now["id"]})
    for _ in range(300):
        if not app.building["running"]:
            break
        time.sleep(0.1)
    assert app.building["error"] is None and app.data.graph == "clinic_graph"
    with pytest.raises(ValueError, match="preview again"):
        app.build({"id": now["id"]})
    count = {r: {l["label"]: l["visible"] for l in app.data.overview(r)["labels"]} for r in ("start_desk", "start_books")}
    assert count["start_desk"]["Pets"] == 3 and count["start_desk"]["Invoices"] is None and count["start_books"]["Invoices"] == 2
    at = app.state()
    assert [g["graph"] for g in at["graphs"]] == ["clinic_graph"] and {s["schema"] for s in at["schemas"]} == {"clinic", "shop"}
    with pytest.raises(ValueError, match="taken"):
        app.preview({"schema": "clinic", "graph": "clinic_graph"})
    for bad in ("a b", "x'; DROP", "", "1a"):
        with pytest.raises(ValueError, match="graph name"):
            app.preview({"schema": "clinic", "graph": bad})
    # a reader who signs in opens the graph as themself, and is told what it lacks to build another
    lee = Start()
    lee.begin(as_login(dsn, "start_lee"))
    assert lee.data.graph == "clinic_graph" and "start_books" not in lee.data.session()["roles"]
    plan = lee.preview({"schema": "clinic", "graph": "lee_graph"})
    assert plan["lacks"] == ("CREATE on the database" if where == "clinic" else
                             "superuser rights, which Apache AGE asks for to make a graph")
    assert plan["command"].endswith("--schema clinic --graph lee_graph")
    with pytest.raises(ValueError, match="cannot build"):
        lee.build({"id": plan["id"]})


def test_the_owner_of_the_tables_can_build_without_being_superuser_except_on_age(clinic, age_clinic):
    app = Start()
    app.begin(as_login(age_clinic, "start_maker"))
    assert "Apache AGE" in app.preview({"schema": "clinic", "graph": "clinic_graph"})["lacks"]
    app.begin(as_login(clinic, "start_maker"))
    plan = app.preview({"schema": "clinic", "graph": "clinic_graph"})
    assert plan["lacks"] is None
    app.build({"id": plan["id"]})
    while app.building["running"]:
        time.sleep(0.05)
    assert app.building["error"] is None
    assert {l["label"]: l["visible"] for l in app.data.overview()["labels"]}["Pets"] == 3


def test_a_failed_build_says_where_and_leaves_the_app_usable(clinic, monkeypatch):
    app = Start()
    app.begin(as_login(clinic, "start_boss"))
    plan = app.preview({"schema": "clinic", "graph": "clinic_graph"})
    with db.connect(clinic) as conn:
        conn.execute("ALTER TABLE clinic.pets DROP COLUMN name")
    app.build({"id": plan["id"]})
    while app.building["running"]:
        time.sleep(0.05)
    assert app.building["step"] == "load" and "name" in app.building["error"] and SECRET not in app.building["error"]
    assert app.state()["connected"]


def test_the_command_prints_a_link_that_opens_the_graph(clinic):
    p = subprocess.Popen([sys.executable, "-m", "governed_ontology.cli", "start", "--dsn", clinic, "--port", "0", "--no-browser"],
                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        said = ""
        while "Ctrl+C" not in said:
            line = p.stdout.readline()
            assert line, said
            said += line
        link = re.search(r"http://127\.0\.0\.1:\d+/enter\?key=\S+", said).group()
        assert request(link, header=False)[0] == 200 and request(link, header=False)[0] == 403
        assert "test@" not in said  # the DSN's password
    finally:
        p.terminate()


def test_from_an_empty_browser_to_a_graph(clinic, chromium):  # noqa: F811
    """Six steps: open the link, fill in the form, connect, preview, build, open."""
    app, good = Start(), conninfo_to_dict(as_login(clinic, "start_boss"))
    with running(serve(app, 0)) as url, opened(chromium, app.link(url.split("/")[2])) as page:
        assert page.url == url and page.context.cookies()[0]["httpOnly"]
        for k, name in (("host", "host"), ("port", "port"), ("database", "dbname"), ("user", "user")):
            page.fill(f"input[name={k}]", good[name])
        page.fill("input[name=password]", SECRET)
        page.click("button.primary")
        page.wait_for_selector("text=Build a graph from your tables")
        assert "None yet" in page.inner_text("#main") and SECRET not in page.content()
        page.click("tr:has-text('clinic') button")
        page.wait_for_selector("#build")
        text = page.inner_text("#main")
        assert "start_kim" in text and "start_lee" in text and "clinic_graph_approver" in text
        page.click("#build")
        page.click("#open", timeout=30_000)
        page.wait_for_selector("#role")
        settled(page)
        assert page.inner_text("#graph-name") == "clinic_graph"
        page.select_option("#role", "start_desk")
        settled(page)
        assert page.evaluate("() => window.explore.cy.nodes().length") == 5  # 2 owners and 3 pets, no invoice
        page.click("#graph-name")
        page.wait_for_selector("text=Graphs in this database")
        page.click("tr:has-text('clinic_graph') button")
        page.wait_for_selector("#role")
        settled(page)
        page.click("#graph-name")
        page.click("text=Disconnect")
        page.wait_for_selector("input[name=password]")
        assert page.input_value("input[name=password]") == ""


def test_the_form_says_why_it_did_not_connect(clinic, chromium):  # noqa: F811
    app = Start()
    app.begin(as_login(clinic, "start_lee").replace(SECRET, "old-pass"))
    assert app.trouble and app.dsn is None
    with running(serve(app, 0)) as url:
        context = chromium.new_context()
        page = context.new_page()  # not opened(): the browser reports the refused request as an error
        page.goto(app.link(url.split("/")[2]))
        page.wait_for_selector(".err")
        assert "password authentication failed" in page.inner_text(".err") and "old-pass" not in page.content()
        context.close()


def test_begin_reports_a_missing_graph_and_stays_connected(clinic):
    app = Start()
    app.begin(clinic, "nothere")
    assert app.data is None and "nothere" in app.trouble and app.state()["connected"]
    assert psycopg.connect(app.dsn).info.dbname
