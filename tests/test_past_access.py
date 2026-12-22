"""A past instant is read with the access of then and of now: a role needs both (labels and row ACL)."""

from datetime import UTC, datetime, timedelta

import pytest
from test_e2e import drafted, inheriting_spec, roles

from governed_ontology import access_history, audit, backend, db, loader
from governed_ontology.cli import apply_spec

T = [datetime(2026, m, 1, tzinfo=UTC) for m in range(1, 7)]
MID = [t + timedelta(days=10) for t in T]
READERS = ["sales", "sales_north", "sales_south", "all_regions", "support", "finance"]


@pytest.fixture(params=["age", "postgres"])
def shop(request):
    dsn = request.getfixturevalue("database" if request.param == "age" else "plain_database")
    with db.connect(dsn) as conn:
        roles(conn)
        conn.execute("CREATE ROLE sales_south IN ROLE sales, region_south; "
                     "CREATE ROLE all_regions IN ROLE sales, region_north, region_south")
        yield conn, request.param
        conn.rollback()
        conn.execute("DROP ROLE sales_south; DROP ROLE all_regions")


def prepare(conn, store, spec=None):
    spec = spec or drafted(conn)[0]
    spec.store = store
    if store == "postgres":
        spec.vle_roles = []
    apply_spec(conn, spec)
    return spec


def seen(conn, role, label, prop="name", **when):
    """What role reads of label, or "denied"."""
    try:
        with conn.transaction(), db.as_role(conn, role, *(when.get(k) and when[k].isoformat() for k in ("as_of", "known_at"))):
            rows = conn.execute(f'SELECT properties::text FROM shopgraph."{label}"').fetchall()
    except Exception as e:
        assert "permission denied" in str(e)
        return "denied"
    return sorted(db.loads(p)[prop] for (p,) in rows)


def no_leak(conn, spec, at):
    results = audit.run(conn, spec, READERS, at)
    bad = [str(r) for r in results if r.leaked or r.missing or r.skipped]
    assert not bad, bad


def test_a_row_that_moved_needs_the_role_of_then_and_of_now(shop):
    conn, store = shop
    spec = prepare(conn, store)
    loader.load(conn, conn, spec, T[0])
    clock = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")  # Cyd: north, then south
    loader.load(conn, conn, spec, T[1])
    assert seen(conn, "sales_north", "Customers", as_of=MID[0]) == ["Ada"]
    assert seen(conn, "sales_south", "Customers", as_of=MID[0]) == ["Brook"]
    assert seen(conn, "all_regions", "Customers", as_of=MID[0]) == ["Ada", "Brook", "Cyd"]
    assert seen(conn, "sales_south", "Customers", as_of=MID[1]) == ["Brook", "Cyd"]
    assert seen(conn, "sales_north", "Customers", known_at=clock) == ["Ada"]  # transaction time follows the same rule
    assert len(seen(conn, "sales_north", "ORDERS_CUSTOMER", "_key", as_of=MID[0])) == 1  # nor the edge to Cyd
    for t in MID[:2]:
        no_leak(conn, spec, t)

    conn.execute("DELETE FROM shop.orders WHERE customer_id = 3")
    conn.execute("DELETE FROM shop.customers WHERE id = 3")  # a deleted row: the value it had last
    loader.load(conn, conn, spec, T[2])
    assert seen(conn, "sales_north", "Customers", as_of=MID[0]) == ["Ada"]
    assert seen(conn, "all_regions", "Customers", as_of=MID[0]) == ["Ada", "Brook", "Cyd"]
    assert seen(conn, "sales_south", "Customers", as_of=MID[1]) == ["Brook", "Cyd"]

    conn.execute("INSERT INTO shop.customers VALUES (3, 'Cyd', 'north', NULL)")  # and back in the north
    loader.load(conn, conn, spec, T[3])
    assert seen(conn, "sales_north", "Customers", as_of=MID[0]) == ["Ada", "Cyd"]
    assert seen(conn, "sales_south", "Customers", as_of=MID[1]) == ["Brook"]
    for t in MID[:4]:
        no_leak(conn, spec, t)


def test_a_child_that_inherits_access_follows_the_same_rule(shop):
    conn, store = shop
    spec = prepare(conn, store, inheriting_spec(conn))
    loader.load(conn, conn, spec, T[0])
    conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")
    loader.load(conn, conn, spec, T[1])
    conn.execute("DELETE FROM shop.payments WHERE order_id = 101")
    conn.execute("DELETE FROM shop.orders WHERE id = 101")
    loader.load(conn, conn, spec, T[2])
    assert seen(conn, "sales_north", "Orders", "id", as_of=MID[0]) == [100]
    assert seen(conn, "sales_south", "Orders", "id", as_of=MID[0]) == [101]
    assert seen(conn, "all_regions", "Orders", "id", as_of=MID[0]) == [100, 101, 102]
    for t in MID[:3]:
        no_leak(conn, spec, t)


def test_a_reader_added_later_does_not_read_the_past(shop):
    conn, store = shop
    spec = prepare(conn, store)
    spec.labels["Payments"].readers = ["finance"]
    spec.labels["PAYMENTS_ORDER"].readers = ["finance"]
    apply_spec(conn, spec)
    loader.load(conn, conn, spec, T[0])
    spec.labels["Payments"].readers = ["finance", "sales"]
    spec.labels["Products"].readers = ["support"]
    apply_spec(conn, spec)
    assert seen(conn, "sales", "Payments", "id") == [1000, 1001]  # now, before the next load too
    loader.load(conn, conn, spec, T[1])
    assert seen(conn, "sales", "Payments", "id") == [1000, 1001]
    assert seen(conn, "sales", "Payments", "id", as_of=MID[1]) == [1000, 1001]
    assert seen(conn, "sales", "Payments", "id", as_of=MID[0]) == []
    assert seen(conn, "finance", "Payments", "id", as_of=MID[0]) == [1000, 1001]
    assert seen(conn, "sales", "Products", as_of=MID[0]) == "denied"  # dropped: neither now nor then
    with conn.transaction(), db.as_role(conn, "sales", MID[0].isoformat()):  # nor through the parent table
        parent = "_ag_label_vertex" if store == "age" else "_vertex"
        labels = {r[0] for r in conn.execute(f'SELECT DISTINCT tableoid::regclass::text FROM shopgraph."{parent}"')}
    assert not any("Payments" in l or "Products" in l for l in labels) and labels
    for t in MID[:2]:
        no_leak(conn, spec, t)
    # a snapshot of then is not opened to the later reader either
    backend.for_spec(conn, spec).snapshot(spec, MID[0], "jan")
    assert not conn.execute("SELECT has_table_privilege('sales', 'jan.\"Payments\"', 'SELECT')").fetchone()[0]
    assert conn.execute("SELECT has_table_privilege('finance', 'jan.\"Payments\"', 'SELECT')").fetchone()[0]


def test_a_label_added_or_renamed_later(shop):
    conn, store = shop
    spec = prepare(conn, store)
    late = {n: spec.labels.pop(n) for n in ("Reviews",)}
    loader.load(conn, conn, spec, T[0])
    spec.labels |= late
    products = spec.labels.pop("Products")
    products.name, products.renamed_from, products.readers = "Goods", "Products", ["sales", "support", "finance"]
    spec.labels["Goods"] = products
    spec.labels["ORDERS_PRODUCT"].to_label = "Goods"
    apply_spec(conn, spec)
    loader.load(conn, conn, spec, T[1])
    assert seen(conn, "sales", "Goods", as_of=MID[0]) == ["Kettle", "Teapot"]  # under its new name
    assert seen(conn, "finance", "Goods", as_of=MID[0]) == []
    assert seen(conn, "finance", "Goods", as_of=MID[1]) == ["Kettle", "Teapot"]
    then = access_history.readers_at(conn, "shopgraph", MID[0])
    assert "sales" in then["Reviews"] and "Products" not in then  # a label takes the readers of its first load


def test_apply_covers_loads_made_before_past_access_was_kept(shop):
    conn, store = shop
    spec = prepare(conn, store)
    loader.load(conn, conn, spec, T[0])
    conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")
    loader.load(conn, conn, spec, T[1])
    t = 'shopgraph."Customers"'
    for gid, props in conn.execute(f"SELECT id::text, properties::text FROM {t}").fetchall():
        p = db.loads(props)
        if p.pop("_acl_now", None):
            d = backend.for_spec(conn, spec).dialect
            conn.execute(f"UPDATE {t} SET properties = %s::{d.props} WHERE id {d.eq} %s::{d.gid}", (db.dumps(p), gid))
    assert seen(conn, "sales_north", "Customers", as_of=MID[0]) == ["Ada", "Cyd"]
    assert any(r.leaked for r in audit.run(conn, spec, ["sales_north"], MID[0]))  # audit does not trust the stamp
    apply_spec(conn, spec)
    assert seen(conn, "sales_north", "Customers", as_of=MID[0]) == ["Ada"]
    no_leak(conn, spec, MID[0])


def test_readers_of_past_loads_come_from_the_versions_they_ran_under(plain_database):
    from governed_ontology import governance
    with db.connect(plain_database) as conn:
        spec = prepare(conn, "postgres")
        governance.install(conn)
        for v, readers in ((1, ["finance"]), (2, ["finance", "sales"])):
            spec.version, spec.labels["Payments"].readers = v, readers
            governance.propose(conn, spec)
            loader.load(conn, conn, spec, T[v - 1], ontology_version=v)
        loader.load(conn, conn, spec, T[2], ontology_version=2)
        conn.execute("DROP TABLE governed_ontology.reader_history")
        access_history.backfill(conn, "shopgraph")
        rows = conn.execute("SELECT as_of, readers->'Payments' FROM governed_ontology.reader_history ORDER BY 1").fetchall()
        assert rows == [(T[0], ["finance"]), (T[1], ["finance", "sales"])]


def test_a_session_cannot_ask_what_another_role_could_read(shop):
    conn, store = shop
    spec = prepare(conn, store)
    loader.load(conn, conn, spec, T[0])
    loader.load(conn, conn, spec, T[1])
    conn.execute("CREATE ROLE nosy LOGIN PASSWORD 'x'")
    try:
        info = conn.info
        with db.connect(f"postgresql://nosy:x@{info.host}:{info.port}/{info.dbname}") as other:
            q = "SELECT cardinality(governed_ontology.blocked_then('shopgraph', %s))"
            other.execute("SELECT set_config('governed_ontology.as_of', %s, false)", (MID[0].isoformat(),))
            assert other.execute(q, ("finance",)).fetchone()[0] >= len(spec.labels)  # everything, whatever finance reads
    finally:
        conn.execute("DROP ROLE nosy")
