"""The timeline of a graph, tags that pin an instant, and a retention policy that keeps what is pinned."""

import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from click.testing import CliRunner
from test_past_access import no_leak, prepare, seen, shop  # noqa: F401

from governed_ontology import db, governance, instants, loader, prune, status
from governed_ontology.cli import main
from governed_ontology.mcp_server import ToolError, Tools

DAY = timedelta(days=1)
NOW = datetime(2026, 7, 1, tzinfo=UTC)


def policy(a, d=None, m=None):
    return prune.Policy(a * DAY, d and d * DAY, prune.FOREVER if m == "forever" else m and m * DAY)


# ---------------------------------------------------------------- the policy, without a database

def test_a_policy_keeps_all_then_one_a_day_then_one_a_month():
    loads = [NOW - timedelta(hours=6 * i) for i in range(4 * 365)][::-1]
    plan = prune.make_plan(loads, [], NOW, policy=policy(7, 90, "forever"))
    why = [w for w in plan.loads.values() if w]
    assert why.count("all") == 4 * 7 + 1
    daily = [l for l, w in plan.loads.items() if w == "daily"]
    assert len(daily) == len({l.date() for l in daily}) == 83 and all(l.hour == 18 for l in daily[:-1])
    monthly = [l for l, w in plan.loads.items() if w == "monthly"]
    assert len(monthly) == len({(l.year, l.month) for l in monthly}) == 10
    assert monthly[0].date().isoformat() == "2025-07-31"
    # running it every day keeps what a single run keeps: a month's last load is always some day's last load
    left = loads[:-1]
    for back in range(120, -1, -1):
        now = NOW - back * DAY
        kept = prune.make_plan([l for l in left if l <= now], [], now, policy=policy(7, 90, "forever")).loads
        left = [l for l in left if l > now or kept[l]]
    assert [l for l in left if l < NOW - 90 * DAY and (l + DAY).day == 1] == [l for l in monthly if (l + DAY).day == 1]


def test_days_and_months_start_in_the_given_zone():
    loads = [datetime(2026, 5, 31, 14, tzinfo=UTC), datetime(2026, 5, 31, 16, tzinfo=UTC), datetime(2026, 6, 30, tzinfo=UTC)]
    assert [bool(w) for w in prune.make_plan(loads, [], NOW, policy=policy(1, 90)).loads.values()] == [False, True, True]
    # 14:00 UTC is the 31st in Seoul and 16:00 UTC the 1st of June
    assert all(prune.make_plan(loads, [], NOW, policy=policy(1, 90), zone=ZoneInfo("Asia/Seoul")).loads.values())


def test_a_tag_keeps_the_load_it_falls_in_and_the_last_load_always_stays():
    loads = [NOW - n * DAY for n in (300, 200, 100, 50)]
    plan = prune.make_plan(loads, [NOW - 150 * DAY], NOW, policy=policy(7))
    assert list(plan.loads.values()) == [None, "tagged", None, "all"]
    assert (loads[1], loads[2]) in plan.ranges
    with pytest.raises(ValueError, match="longer than"):
        policy(7, 3)


# ---------------------------------------------------------------- on a graph

T = [datetime(2026, m, 1, tzinfo=UTC) for m in range(1, 7)]
MID = [t + 10 * DAY for t in T]


def history(conn, store, spec=None):
    """Six loads: each renames Ada; Cyd moves south at the 2nd, back north at the 5th; Brook's order goes at the 4th."""
    governance.install(conn)
    spec = spec or prepare(conn, store)
    for i, t in enumerate(T):
        conn.execute("UPDATE shop.customers SET name = %s WHERE id = 1", (f"Ada {i}",))
        if i in (1, 4):
            conn.execute("UPDATE shop.customers SET region = %s WHERE id = 3", ("south" if i == 1 else "north",))
        if i == 3:
            conn.execute("DELETE FROM shop.payments WHERE order_id = 101; DELETE FROM shop.orders WHERE id = 101")
        loader.load(conn, conn, spec, t)
    return spec


def state(conn, at):
    """Everything the owner's reader of both regions sees at an instant."""
    return {l: seen(conn, "all_regions", l, "_key", as_of=at) for l in ("Customers", "Orders", "ORDERS_CUSTOMER")} | {
        "names": seen(conn, "all_regions", "Customers", as_of=at)}


def test_a_pinned_instant_survives_cleanup_and_thinned_ones_say_so(shop, tmp_path):  # noqa: F811
    conn, store = shop
    spec = history(conn, store)
    dsn = conn.info.dsn + " password=test"
    before = {t: state(conn, t) for t in MID}
    assert instants.add_tag(conn, "shopgraph", "audit-feb", MID[1], "the February report") == MID[1]
    assert instants.add_tag(conn, "shopgraph", "latest") == T[5]  # the last load, when no instant is given
    p = policy(40)  # from 1 July: the loads of 1 May (the state 40 days ago) and 1 June
    dry = prune.prune(conn, "shopgraph", policy=p, now=NOW)
    assert dry and dry.lost == [T[0], T[2], T[3]]
    assert {t: state(conn, t) for t in MID} == before  # a preview deletes nothing
    assert prune.prune(conn, "shopgraph", policy=p, now=NOW, apply=True) == dry
    for t in (MID[1], MID[4], MID[5]):
        assert state(conn, t) == before[t]
        no_leak(conn, spec, t)
    assert state(conn, MID[2]) != before[MID[2]]

    events = instants.timeline(conn, "shopgraph", role="sales_north")["events"]
    assert [(e["kind"], e.get("name"), e["whole"]) for e in events] == [
        ("tag", "latest", True), ("load", None, True), ("load", None, True), ("load", None, False), ("load", None, False),
        ("tag", "audit-feb", True), ("load", None, True), ("load", None, False)]
    assert "loaded_by" not in json.dumps(events) and "postgres" not in json.dumps(events)
    assert any("3 of 6 loads can no longer be read whole" in n for n in status.check(conn, "shopgraph").notes)

    tools = Tools(dsn, "shopgraph")

    def ask(at):
        if store == "postgres":
            return tools.sql('SELECT properties->>\'name\' FROM "Customers"', as_of=at, role="sales_north")
        return tools.query("MATCH (c:Customers) RETURN c.name", as_of=at, role="sales_north")
    assert "warning" not in ask("audit-feb") and ask("audit-feb")["as_of"] == MID[1].isoformat()
    warned = ask(MID[2].isoformat())["warning"]
    assert T[1].isoformat() in warned and T[4].isoformat() in warned  # the nearest whole ones on either side
    with pytest.raises(ToolError, match="name of a tag"):
        ask("no-such-tag")

    # another prune forgets a deleted tag, and only then
    assert prune.prune(conn, "shopgraph", policy=p, now=NOW) == {}
    instants.drop_tag(conn, "shopgraph", "audit-feb")
    assert prune.prune(conn, "shopgraph", policy=p, now=NOW, apply=True).lost == [T[1]]
    with pytest.raises(instants.InstantError, match="prune deleted versions"):
        instants.add_tag(conn, "shopgraph", "too-late", MID[1])


def test_cleanup_does_not_reopen_a_row_whose_later_version_it_deleted(shop):  # noqa: F811
    conn, store = shop
    spec = prepare(conn, store)
    loader.load(conn, conn, spec, T[0])
    conn.execute("UPDATE shop.customers SET region = 'south' WHERE id = 3")  # Cyd leaves the north
    loader.load(conn, conn, spec, T[1])
    conn.execute("DELETE FROM shop.orders WHERE customer_id = 3; DELETE FROM shop.customers WHERE id = 3")
    loader.load(conn, conn, spec, T[2])
    instants.add_tag(conn, "shopgraph", "january", MID[0])
    assert seen(conn, "sales_north", "Customers", as_of=MID[0]) == ["Ada"]
    prune.prune(conn, "shopgraph", policy=policy(40), now=NOW, apply=True)  # Cyd's southern version goes
    for _ in range(2):
        assert seen(conn, "sales_north", "Customers", as_of=MID[0]) == ["Ada"]
        assert seen(conn, "all_regions", "Customers", as_of=MID[0]) == ["Ada", "Brook", "Cyd"]
        no_leak(conn, spec, MID[0])
        loader.load(conn, conn, spec, NOW + _ * DAY)  # a load works the stamps out again


def test_who_may_tag_and_who_sees_the_timeline(shop):  # noqa: F811
    conn, store = shop
    governance.install(conn)
    spec = prepare(conn, store)
    governance.propose(conn, spec)
    conn.execute("DO $$ BEGIN CREATE ROLE tl_reviewer IN ROLE ontology_owner; EXCEPTION WHEN duplicate_object THEN END $$;"
                 "DO $$ BEGIN CREATE ROLE tl_nobody; EXCEPTION WHEN duplicate_object THEN END $$")
    try:
        with conn.transaction(), db.as_role(conn, "tl_reviewer"):
            governance.approve(conn, "shopgraph", 1)
        governance.record_apply(conn, spec)
        loader.load(conn, conn, spec, T[0], ontology_version=1)
        kinds = [e["kind"] for e in instants.timeline(conn, "shopgraph", role="finance")["events"]]
        assert sorted(kinds) == ["applied", "approved", "load"]
        with pytest.raises(instants.InstantError, match="reads no label"):
            instants.timeline(conn, "shopgraph", role="tl_nobody")
        with pytest.raises(Exception, match="row-level security|permission denied"), conn.transaction(), \
                db.as_role(conn, "sales"):
            instants.add_tag(conn, "shopgraph", "mine", T[0])
        with conn.transaction(), db.as_role(conn, "tl_reviewer"):
            instants.add_tag(conn, "shopgraph", "reviewed", T[0])
        with conn.transaction(), db.as_role(conn, "sales"):
            assert instants.tags(conn, "shopgraph") == []  # nor who made which
    finally:
        conn.rollback()
        conn.execute("DROP OWNED BY tl_reviewer; DROP ROLE tl_reviewer; DROP ROLE tl_nobody")


@pytest.mark.parametrize("name", ["now", "today", "2026-01-01", "a b", "", "infinity", "-x"])
def test_a_tag_name_is_never_a_time(shop, name):  # noqa: F811
    conn, store = shop
    if store == "age":
        pytest.skip("the check does not depend on the store")
    with pytest.raises(instants.InstantError):
        instants.add_tag(conn, "shopgraph", name, T[0])


def test_the_commands(shop, tmp_path):  # noqa: F811
    conn, store = shop
    spec = history(conn, store)
    dsn = conn.info.dsn + " password=test"

    def run(*args, code=0):
        r = CliRunner().invoke(main, [*args, "--graph", "shopgraph", "--dsn", dsn])
        assert r.exit_code == code, r.output
        return r.output
    assert "tagged q1: shopgraph as of 2026-03-11" in run("tag", "q1", "--as-of", "2026-03-11", "--note", "quarter")
    assert "already has a tag" in run("tag", "q1", code=1)
    assert "in the future" in run("tag", "later", "--as-of", "2999-01-01", code=1)
    assert "quarter" in run("tag")
    assert "q1: quarter" in run("timeline")
    since = json.loads(run("timeline", "--json", "--since", "q1", "--limit", "1"))
    assert [e["kind"] for e in since["events"]] == ["load", "tag"] and since["more"]
    preview = run("prune", "--keep-all", "1d", "--keep-daily", "2d", "--time-zone", "Asia/Seoul")
    assert "would prune" in preview and "tagged 1" in preview and "every load for 1d, one a day up to 2d" in preview
    assert "give --before" in run("prune", code=2)
    assert "longer than" in run("prune", "--keep-all", "7d", "--keep-daily", "1d", code=1)
    out = json.loads(run("prune", "--keep-all", "1d", "--yes", "--json"))
    assert out["applied"] and [l["as_of"][:10] for l in out["loads"] if l["kept"]] == ["2026-03-01", "2026-06-01"]
    assert "[thinned]" in run("timeline")
    (tmp_path / "spec.yaml").write_text(spec.to_yaml(), encoding="utf-8")
    given = ("--spec", str(tmp_path / "spec.yaml"))
    assert "rows are missing" in run("snapshot", "--as-of", "2026-02-10", "--target", "copy", *given, code=1)
    assert "0 leaking" in run("audit", "--as-of", "q1", *given)
    assert "deleted q1" in run("tag", "q1", "--delete")


def test_a_prune_log_from_an_earlier_release_still_counts(shop):  # noqa: F811
    conn, store = shop
    history(conn, store)
    conn.execute(prune.PRUNE_LOG)
    conn.execute("INSERT INTO governed_ontology.prune_log (graph, before, counts) VALUES ('shopgraph', %s, '{\"Customers\": 1}')",
                 (T[2],))
    assert instants.thinned(conn, "shopgraph", MID[0]) == [None, T[2]]
    assert instants.thinned(conn, "shopgraph", MID[2]) is None
    prune.prune(conn, "shopgraph", T[3], apply=True)  # adds the columns
    assert instants.thinned(conn, "shopgraph", MID[2]) == [None, T[3]]
