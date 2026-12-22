"""A MariaDB source: drafting, inferring, loading into AGE and following revokes, as with a PostgreSQL source."""

import uuid

import psycopg
import pytest
import yaml
from click.testing import CliRunner

from governed_ontology import mariadb, source
from governed_ontology.cli import main

pymysql = pytest.importorskip("pymysql")


def run(*args, ok=True):
    result = CliRunner().invoke(main, list(args), catch_exceptions=False)
    if ok:
        assert result.exit_code == 0, result.output
    return result


# The shop of demos/shop/source.sql in MariaDB, plus a code table whose references differ only in case.
SHOP = """
CREATE TABLE customers (id int PRIMARY KEY, name varchar(40) NOT NULL, region varchar(10) NOT NULL,
                        email varchar(80) COMMENT 'contact address');
CREATE TABLE products  (id int PRIMARY KEY, name varchar(40) NOT NULL, price decimal(10,2) NOT NULL);
CREATE TABLE orders    (id int PRIMARY KEY, customer_id int NOT NULL, product_id int NOT NULL, quantity int NOT NULL,
                        FOREIGN KEY (customer_id) REFERENCES customers(id),
                        FOREIGN KEY (product_id) REFERENCES products(id));
CREATE TABLE payments  (id int PRIMARY KEY, order_id int NOT NULL, card_last4 char(4) NOT NULL,
                        FOREIGN KEY (order_id) REFERENCES orders(id));
CREATE TABLE reviews   (id int PRIMARY KEY, product_id int NOT NULL, written_by int NOT NULL, rating int NOT NULL);
CREATE TABLE codes     (code varchar(8) PRIMARY KEY, label varchar(20));
CREATE TABLE uses      (id int PRIMARY KEY, codes_code varchar(8));
INSERT INTO customers VALUES (1, 'Ada', 'north', 'ada@example.com'), (2, 'Brook', 'south', 'brook@example.com'),
                             (3, 'Cyd', 'north', NULL);
INSERT INTO products VALUES (10, 'Kettle', 39.90), (11, 'Teapot', 24.50);
INSERT INTO orders VALUES (100, 1, 10, 1), (101, 2, 11, 2), (102, 3, 11, 1);
INSERT INTO payments VALUES (1000, 100, '4242'), (1001, 101, '1881');
INSERT INTO reviews VALUES (1, 10, 1, 5), (2, 11, 2, 4), (3, 11, 3, 5), (4, 10, 2, 4);
INSERT INTO codes VALUES ('AB', 'a'), ('CD', 'c'), ('EF', 'e');
INSERT INTO uses VALUES (1, 'ab'), (2, 'cd'), (3, 'ef');
"""


@pytest.fixture
def maria(mariadb_server):
    """(loader DSN, login without the mysql grant tables and, until a test grants it, without SELECT,
    root DSN, database): a fresh shop database."""
    db = f"shop_{uuid.uuid4().hex[:8]}"
    loader, plain = f"ld_{db[-8:]}", f"pl_{db[-8:]}"
    root = mariadb.connect(f"{mariadb_server}/")
    try:
        root.execute(f"CREATE DATABASE {db}")
        root.execute(f"USE {db}")
        for stmt in filter(str.strip, SHOP.split(";")):
            root.execute(stmt)
        for r in ("sales", "support", "finance"):
            root.execute(f"CREATE ROLE IF NOT EXISTS {r}")
        root.execute(f"GRANT SELECT ON {db}.customers TO sales")
        root.execute(f"GRANT SELECT ON {db}.products TO sales")
        root.execute(f"GRANT SELECT ON {db}.orders TO sales")
        root.execute(f"GRANT SELECT ON {db}.reviews TO sales")
        root.execute(f"GRANT SELECT ON {db}.customers TO support")
        root.execute(f"GRANT SELECT ON {db}.products TO support")
        root.execute(f"GRANT SELECT ON {db}.reviews TO support")
        root.execute(f"GRANT SELECT (id, order_id) ON {db}.payments TO support")
        root.execute(f"GRANT SELECT ON {db}.orders TO finance")
        root.execute(f"GRANT SELECT ON {db}.payments TO finance")
        root.execute(f"GRANT SELECT ON {db}.customers TO finance")
        for user in (loader, plain):
            root.execute(f"CREATE USER '{user}'@'%' IDENTIFIED BY 'pw'")
        root.execute(f"GRANT SELECT ON {db}.* TO '{loader}'@'%'")  # the login: left out of the readers
        for t in ("tables_priv", "db", "columns_priv"):
            root.execute(f"GRANT SELECT ON mysql.{t} TO '{loader}'@'%'")
        hostport = mariadb_server.split("@", 1)[1]
        yield f"mysql://{loader}:pw@{hostport}/{db}", f"mysql://{plain}:pw@{hostport}/{db}", mariadb_server, db
    finally:
        root.execute(f"DROP DATABASE IF EXISTS {db}")
        root.execute(f"DROP USER IF EXISTS '{loader}'@'%', '{plain}'@'%'")
        root.close()


def test_types_and_names():
    assert mariadb.pg_type("int(11)", "int") == ("integer", "N")
    assert mariadb.pg_type("bigint(20) unsigned", "bigint") == ("numeric(20,0)", "N")
    assert mariadb.pg_type("tinyint(1)", "tinyint") == ("boolean", "B")
    assert mariadb.pg_type("char(3)", "char") == ("character(3)", "S")
    assert mariadb.pg_type("varchar(20)", "varchar") == ("character varying(20)", "S")
    assert mariadb.pg_type("datetime", "datetime")[1] == "D"
    assert mariadb.pg_type("longblob", "longblob") == ("bytea", "X")
    assert mariadb.grantee_name("'alice'@'%'") == "alice"
    assert mariadb.grantee_name("'analyst'@''") == "analyst"
    assert mariadb.grantee_name("'o''neil'@'10.%'") == "o'neil"
    assert mariadb.qi("a`b") == "`a``b`"
    assert source.default_schema("mysql://u@h/shop") == "shop"
    assert source.default_schema("postgresql://u@h/shop") is None
    assert mariadb.is_dsn("mariadb://u@h/x") and not mariadb.is_dsn("host=h dbname=x")
    kw = mariadb.parse_dsn("mysql://u:p%40ss@h:3307/db?ssl=true&connect_timeout=4")
    assert kw == {"host": "h", "port": 3307, "user": "u", "password": "p@ss", "database": "db",
                  "ssl": {"verify_mode": "none"}, "connect_timeout": 4}
    assert mariadb.parse_dsn("mysql://u@h/db?ssl=true&ssl_ca=/ca.pem")["ssl"] == {"ca": "/ca.pem"}


def test_mysql_pwd(monkeypatch):
    monkeypatch.setenv("MYSQL_PWD", "from-env")
    assert mariadb.parse_dsn("mysql://u@h/db")["password"] == "from-env"
    assert mariadb.parse_dsn("mysql://u:given@h/db")["password"] == "given"


@pytest.mark.integration
def test_init_reads_tables_keys_and_grants(maria, tmp_path):
    loader, _, _, db = maria
    spec_file = tmp_path / "s.yaml"
    out = run("init", "--source", loader, "--graph", "mariagraph", "--no-llm-describe", "-o", str(spec_file)).output
    assert "support can read only columns ['id', 'order_id']" in out
    d = yaml.safe_load(spec_file.read_text(encoding="utf-8"))
    assert d["source"]["schema"] == db  # the DSN's database
    labels = d["labels"]
    assert {"Customers", "Products", "Orders", "Payments", "Reviews", "ORDERS_CUSTOMER", "ORDERS_PRODUCT",
            "PAYMENTS_ORDER"} <= set(labels)
    assert labels["Customers"]["readers"] == ["finance", "sales", "support"]  # roles; the login is left out
    assert labels["Payments"]["readers"] == ["finance"]
    with source.connect(loader) as c:
        t = __import__("governed_ontology.introspect", fromlist=["x"]).read_tables(c, db)
    assert t["customers"].column_types["email"] == ("character varying(80)", "S")
    assert t["customers"].comments["email"] == "contact address"
    assert t["payments"].column_types["card_last4"] == ("character(4)", "S")
    assert [fk.ref_table for fk in t["orders"].foreign_keys] == ["customers", "products"]
    assert "readers match" in run("grants", "--source", loader, str(spec_file)).output


@pytest.mark.integration
def test_infer_compares_values_exactly(maria, tmp_path):
    loader, _, _, db = maria
    naming = tmp_path / "naming.yaml"
    naming.write_text("naming:\n  column_patterns: ['{table}_{key}', '{table}_id']\n  aliases: {product: products}\n",
                      encoding="utf-8")
    spec_file = tmp_path / "s.yaml"
    out = run("init", "--source", loader, "--graph", "mariagraph", "--no-llm-describe", "--naming", str(naming),
              "-o", str(spec_file)).output
    labels = yaml.safe_load(spec_file.read_text(encoding="utf-8"))["labels"]
    assert "REVIEWS_PRODUCT" in labels and "infer: 1 relation(s) added: REVIEWS_PRODUCT" in out
    # 'ab' equals 'AB' in the default collation, but not as a graph key: measured as not contained
    from governed_ontology import infer, introspect
    with source.connect(loader) as c:
        tables = introspect.read_tables(c, db)
        opts = infer.Options(naming=infer.Naming(column_patterns=["{table}_{key}"]))
        cands = {(x.child, x.column, x.parent): x for x in infer.infer(c, db, tables, opts)}
    decoy = cands[("uses", "codes_code", "codes")]
    assert (decoy.distinct, decoy.contained, decoy.accepted) == (3, 0, False)


@pytest.mark.integration
def test_keys_from_data(maria, tmp_path):
    """A table without declared keys gets one from its rows, compared exactly: 'ab' and 'AB' are two values."""
    loader, _, root_dsn, db = maria
    root = mariadb.connect(f"{root_dsn}/{db}")
    try:
        root.execute("CREATE TABLE tag (label varchar(8), tag_id varchar(8), blank varchar(8), note longtext)")
        root.execute("INSERT INTO tag VALUES ('ab', 't1', 'x', 'a'), ('AB', 't2', ' ', 'b'), ('cd', 't3', 'z', 'c')")
    finally:
        root.close()
    from governed_ontology import introspect
    with source.connect(loader) as c:
        tables = introspect.read_tables(c, db)
        notes = introspect.keys_from_data(c, tables, db)
    tags = tables["tag"]
    assert tags.primary_key == ["tag_id"] and tags.unique_keys == [["label"], ["note"]], notes
    assert tables["customers"].key_evidence == {}  # declared
    spec_file = tmp_path / "s.yaml"
    out = run("init", "--source", loader, "--graph", "mariagraph", "--no-llm-describe", "-o", str(spec_file)).output
    labels = yaml.safe_load(spec_file.read_text(encoding="utf-8"))["labels"]
    assert labels["Tag"]["source"]["key"] == ["tag_id"] and labels["Tag"]["inferred"]["method"] == "data_key"
    assert "tag: no declared key; key tag_id found in the data" in out
    run("init", "--source", loader, "--graph", "mariagraph", "--no-llm-describe", "--no-keys-from-data",
        "-o", str(spec_file))
    assert "Tag" not in yaml.safe_load(spec_file.read_text(encoding="utf-8"))["labels"]


@pytest.mark.integration
def test_self_reference_that_copies_its_own_key_is_rejected(maria):
    loader, _, root_dsn, db = maria
    root = mariadb.connect(f"{root_dsn}/{db}")
    try:
        root.execute("CREATE TABLE node (id varchar(5) PRIMARY KEY, node_id varchar(5), parent_node_id varchar(5))")
        root.execute("INSERT INTO node VALUES ('a', 'A', NULL), ('b', 'b', 'a'), ('c', 'c', 'a'), ('d', 'a', 'b')")
    finally:
        root.close()
    from governed_ontology import infer, introspect
    with source.connect(loader) as c:
        tables = introspect.read_tables(c, db)
        assert infer.same_row_share(c, db, tables, "node", "node_id", "id") == 0.5  # 'A' is not 'a'
        cands = infer.infer(c, db, tables, infer.Options(threshold=0.7, naming=infer.Naming(
            column_patterns=["{table}_id", "parent_{table}_id"])))
    by = {(x.child, x.column): x for x in cands}
    assert not by[("node", "node_id")].accepted and by[("node", "parent_node_id")].accepted


@pytest.mark.integration
def test_blank_strings_are_not_values(maria):
    """'' and whitespace-only strings count as no value, like NULL, so a shared '' links nothing."""
    loader, _, root_dsn, db = maria
    root = mariadb.connect(f"{root_dsn}/{db}")
    try:
        root.execute("CREATE TABLE notes (id int PRIMARY KEY, code varchar(8), blank varchar(8))")
        root.execute("INSERT INTO codes VALUES ('', 'none')")
        root.execute("INSERT INTO notes VALUES (1, 'AB', ''), (2, '', ' '), (3, ' \t', ''), (4, NULL, NULL)")
    finally:
        root.close()
    from governed_ontology import infer, introspect
    with source.connect(loader) as c:
        tables = introspect.read_tables(c, db)
        x = infer.Candidate("notes", "code", "codes", "code", "name_rule")
        infer.measure(c, db, x, 100, tables)
        assert (x.distinct, x.contained) == (1, 1)
        x = infer.Candidate("notes", "blank", "codes", "code", "name_rule")
        infer.measure(c, db, x, 100, tables)
        assert (x.distinct, x.contained) == (0, 0)


@pytest.mark.integration
def test_a_misspelled_database_is_named_with_the_ones_there(maria):
    loader, _, _, db = maria
    out = run("init", "--source", loader, "--schema", "shpo", "--graph", "mgraph", ok=False)
    assert out.exit_code == 1 and "no schema shpo" in out.output and db in out.output.split("can read: ")[1]
    run("init", "--source", loader, "--schema", db, "--graph", "mgraph", "--no-llm-describe")


def test_quickstart_loads_into_age_and_follows_revokes(maria, database, tmp_path):
    loader, plain, root_dsn, db = maria
    out = run("quickstart", "--dsn", database, "--source", loader, "--schema", db, "--graph", "mgraph",
              "--no-llm-describe", "-o", str(tmp_path / "q.yaml")).output
    assert "--graph mgraph --source SOURCE_DSN" in out and loader not in out  # its password is not repeated
    with psycopg.connect(database, autocommit=True) as c:
        assert c.execute('SELECT count(*) FROM mgraph."Customers"').fetchone()[0] == 3
        assert c.execute('SELECT count(*) FROM mgraph."ORDERS_CUSTOMER"').fetchone()[0] == 3
        price = c.execute('SELECT properties::text FROM mgraph."Products" LIMIT 1').fetchone()[0]
        assert "price" in price
        c.execute("SET ROLE finance")
        assert c.execute('SELECT count(*) FROM mgraph."Payments"').fetchone()[0] == 2
        c.execute("RESET ROLE")
    root = mariadb.connect(f"{root_dsn}/")
    try:
        root.execute(f"REVOKE SELECT ON {db}.payments FROM finance")
        root.execute(f"GRANT SELECT ON {db}.* TO '{plain.split('//')[1].split(':')[0]}'@'%'")
        # a login that cannot read the mysql grant tables sees only its own grants: never revokes on that
        out = run("load", "--dsn", database, "--source", plain, "--graph", "mgraph").output
        assert "revoked" not in out
        assert "not confirmed" in run("grants", "--source", plain, str(tmp_path / "q.yaml"), ok=False).output
        out = run("load", "--dsn", database, "--source", loader, "--graph", "mgraph").output
        assert "revoked SELECT on Payments from ['finance']" in out
    finally:
        root.close()
    with psycopg.connect(database, autocommit=True) as c:
        c.execute("SET ROLE finance")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            c.execute('SELECT count(*) FROM mgraph."Payments"')
