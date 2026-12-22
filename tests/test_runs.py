"""Every load leaves a run behind, failed and killed ones too, and only those who manage a graph see them."""

import importlib.util
import json
import signal
import subprocess
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import click
import psycopg
import pytest
from click.testing import CliRunner
from test_dashboard import call
from test_dashboard import running as running  # fixture
from test_mcp import served as served  # fixture

from governed_ontology import db, governance, runs, status
from governed_ontology.cli import main
from governed_ontology.cron import Cron, zone_of
from governed_ontology.dashboard import DashboardError, Data, export
from governed_ontology.loader import DuplicateKeyError

AT = datetime(2026, 12, 22, 2, 0, 3, tzinfo=UTC)  # a Tuesday


# ---------------------------------------------------------------- unit


@pytest.mark.parametrize("text, expected", [
    ("0 2 * * *", datetime(2026, 12, 23, 2, 0)),
    ("*/15 9-17 * * mon-fri", datetime(2026, 12, 22, 9, 0)),
    ("30 3 * * 0", datetime(2026, 12, 27, 3, 30)),
    ("30 3 * * 7", datetime(2026, 12, 27, 3, 30)),  # 7 is Sunday too
    ("0 0 1,15 * *", datetime(2027, 1, 1)),
    ("0 0 25 * 3", datetime(2026, 12, 23)),  # both day fields restricted: either one
    ("0 0 29 feb *", datetime(2028, 2, 29)),
    ("5/20 * * * *", datetime(2026, 12, 22, 2, 5)),
    ("@hourly", datetime(2026, 12, 22, 3, 0)),
])
def test_cron_next_run(text, expected):
    assert Cron(text).next(AT) == expected.replace(tzinfo=UTC)


def test_cron_never_and_not_cron():
    assert Cron("0 0 31 2 *").next(AT) is None
    for bad in ("", "nightly", "0 2 * *", "60 2 * * *", "0 2 * * 8", "0 5-2 * * *", "*/0 * * * *", "@every 1h", "0 ² * * *"):
        with pytest.raises(ValueError):
            Cron(bad)


def test_cron_follows_the_time_zone_and_its_clock_changes():
    try:
        seoul, berlin = zone_of("Asia/Seoul"), zone_of("Europe/Berlin")
    except ValueError:
        pytest.skip("this machine has no time zone database")
    assert Cron("0 2 * * *").next(AT, seoul) == datetime(2026, 12, 22, 17, 0, tzinfo=UTC)
    # Berlin skips 02:00 to 03:00 on 28 March 2027, so a 02:30 run is next on the 29th
    assert Cron("30 2 * * *").next(datetime(2027, 3, 27, 12, tzinfo=UTC), berlin) == datetime(2027, 3, 29, 0, 30, tzinfo=UTC)
    # in autumn 02:00 comes twice: an hourly schedule runs in both, a daily one once
    first, second = datetime(2027, 10, 31, 0, 0, tzinfo=UTC), datetime(2027, 10, 31, 1, 0, tzinfo=UTC)
    assert Cron("0 * * * *").next(first, berlin) == second
    assert Cron("0 2 * * *").next(first, berlin) == datetime(2027, 11, 1, 1, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="time zone"):
        zone_of("Mars/Base")


def test_the_run_due_after_one_that_started():
    def due(text, start):
        return runs._due_after(Cron(text), AT.replace(hour=start[0], minute=start[1], second=start[2]), UTC)
    assert due("* * * * *", (10, 0, 3)) == AT.replace(hour=10, minute=1, second=0)
    assert due("0 2 * * *", (2, 0, 3)) == AT.replace(day=23, second=0)
    assert due("0 2 * * *", (1, 59, 45)) == AT.replace(day=23, second=0)  # the database's clock is behind
    assert runs._on_time(Cron("0 2 * * *"), AT, UTC) and not runs._on_time(Cron("0 11 * * *"), AT, UTC)


def test_error_text_keeps_no_credentials_and_no_source_values():
    assert "hunter2" not in runs.error_text(ValueError('missing "=" after "postgresql//u:hunter2@h/db" in connection info'))
    assert "hunter2" not in runs.error_text(ValueError("bad: host=h password=hunter2 user=u"))
    assert "p@ss" not in runs.error_text(ValueError("mysql://u:p@ss@h/db is unreachable"))
    e = DuplicateKeyError("People: duplicate key in people", '["900101-1234567"]')
    assert "900101" in str(e) and runs.error_text(e) == "People: duplicate key in people"
    assert runs.error_text(click.ClickException("a\n  b")) == "a b"
    assert len(runs.error_text(ValueError("x" * 9000))) == 500
    assert runs.error_text(RuntimeError()) == "RuntimeError"


# ---------------------------------------------------------------- with a database


def load(dsn, *args, ok=True):
    r = CliRunner().invoke(main, ["load", "--dsn", dsn, "--source", dsn, "--graph", "shopgraph", *args])
    assert (r.exit_code == 0) is ok, r.output
    return r


def _pages_sample():
    path = Path(__file__).resolve().parents[1] / "docs" / "blog" / "loads_sample.py"
    spec = importlib.util.spec_from_file_location("loads_sample", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.loads()


def report(dsn, **kw):
    with db.connect(dsn) as conn:
        return runs.report(conn, "shopgraph", **kw)


@pytest.mark.integration
def test_a_load_records_what_it_did(served):  # noqa: F811
    admin = served["admin"]
    before = report(admin)
    assert before["runs"] == [] and before["last_success"] is not None  # loads from before runs were recorded still count
    load(admin)
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("UPDATE shop.customers SET name = 'Ada B.' WHERE name = 'Ada L.'")
    load(admin, "--scheduled-by", "0 2 * * *", "--time-zone", "UTC", "--max-age", "1d")
    r = report(admin)
    second, first = r["runs"]
    assert (first["status"], first["trigger"], first["schedule"]) == ("succeeded", "manual", None)
    assert first["rows_read"] > 0 and first["versions_created"] == 0 and first["ontology_version"] == 1
    assert (second["status"], second["trigger"], second["schedule"]) == ("succeeded", "cron", "0 2 * * *")
    # Ada's new version, and the edge that moves to it; as many closed
    assert second["versions_created"] == second["versions_closed"] >= 2 and second["seconds"] > 0
    assert (r["state"], r["max_age"], r["schedule"], r["time_zone"]) == ("fresh", "1d", "0 2 * * *", "UTC")
    assert r["next_run"] > r["now"] and r["missed"] is None and r["failures"] == []
    sample = _pages_sample()["graphs"][0]  # the Pages copy's made-up runs keep the shape of real ones
    assert sample.keys() == r.keys() and sample["runs"][0].keys() == second.keys()


@pytest.mark.integration
def test_failed_loads_are_recorded_and_change_nothing_else(served):  # noqa: F811
    admin = served["admin"]
    load(admin)
    with psycopg.connect(admin, autocommit=True) as c:
        logged = c.execute("SELECT count(*) FROM governed_ontology.load_log").fetchone()
        c.execute("ALTER TABLE shop.customers RENAME TO clients")
    load(admin, "--scheduled-by", "@daily", ok=False)
    down = CliRunner().invoke(main, ["load", "--dsn", admin, "--graph", "shopgraph",
                                     "--source", "postgresql://u:hunter2@127.0.0.1:1/x"])
    assert down.exit_code != 0
    r = report(admin)
    assert [x["status"] for x in r["runs"]] == ["failed", "failed", "succeeded"]
    assert "customers" in r["failures"][1]["error"] and r["failures"][1]["trigger"] == "cron"
    assert "connect" in r["failures"][0]["error"] and "hunter2" not in json.dumps(r, default=str)
    with psycopg.connect(admin, autocommit=True) as c:
        assert c.execute("SELECT count(*) FROM governed_ontology.load_log").fetchone() == logged
        c.execute("ALTER TABLE shop.clients RENAME TO customers")
    with db.connect(admin) as conn:  # status says why the data is not newer
        assert any("latest load run" in n and "failed" in n for n in status.check(conn, "shopgraph").notes)
    load(admin)
    with db.connect(admin) as conn:
        assert not any("latest load run" in n for n in status.check(conn, "shopgraph").notes)


@pytest.mark.integration
def test_a_load_that_loses_its_database_session_is_recorded_as_failed(served, monkeypatch):  # noqa: F811
    from governed_ontology import cli
    admin = served["admin"]

    def cut(conn, tables, spec):
        with psycopg.connect(admin, autocommit=True) as c:
            c.execute("SELECT pg_terminate_backend(%s)", (conn.info.backend_pid,))
        conn.execute("SELECT 1")
    monkeypatch.setattr(cli, "_follow_source_revokes", cut)
    load(admin, ok=False)
    assert [x["status"] for x in report(admin)["runs"]] == ["failed"]


@pytest.mark.integration
def test_a_killed_load_shows_as_interrupted_and_a_live_one_as_running(served):  # noqa: F811
    admin = served["admin"]
    load(admin)
    with psycopg.connect(admin) as holder:  # keeps the load waiting for the graph's load lock
        holder.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || 'shopgraph'))")
        p = subprocess.Popen([sys.executable, "-m", "governed_ontology.cli", "load", "--dsn", admin, "--source", admin,
                              "--graph", "shopgraph"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                if len(r := report(admin)["runs"]) == 2:
                    break
                time.sleep(0.1)
            assert [x["status"] for x in r] == ["running", "succeeded"]
        finally:
            p.send_signal(signal.SIGKILL)
            p.wait()
    for _ in range(100):  # the server notices the closed connection once the lock is free
        r = report(admin)
        if r["runs"][0]["status"] != "running":
            break
        time.sleep(0.1)
    assert r["runs"][0]["status"] == "interrupted" and "killed" in r["failures"][0]["error"]


@pytest.mark.integration
def test_freshness_and_missed_runs(served):  # noqa: F811
    admin = served["admin"]
    load(admin, "--scheduled-by", "0 * * * *", "--time-zone", "UTC", "--max-age", "2h")
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("UPDATE governed_ontology.load_run SET started_at = started_at - interval '5 hours', "
                  "finished_at = finished_at - interval '5 hours'")
        c.execute("UPDATE governed_ontology.load_log SET loaded_at = loaded_at - interval '5 hours'")
    r = report(admin)
    assert r["state"] == "stale" and r["now"] - r["missed"] > timedelta(hours=3)
    load(admin)  # by hand: the data is fresh again, but the schedule still missed its runs
    r = report(admin)
    assert r["state"] == "fresh" and r["missed"] and r["schedule"] == "0 * * * *"
    with psycopg.connect(admin, autocommit=True) as c:  # no zone recorded, and the runs are off the schedule in UTC
        c.execute("UPDATE governed_ontology.load_run SET time_zone = NULL, "
                  "started_at = date_trunc('hour', started_at) + interval '30 minutes'")
    r = report(admin)
    assert (r["next_run"], r["missed"]) == (None, None) and "--time-zone" in r["note"]
    load(admin, "--scheduled-by", "airflow")  # not a cron expression: recorded, the next run is unknown
    r = report(admin)
    assert (r["next_run"], r["missed"], r["max_age"], r["state"]) == (None, None, None, "unknown") and "five fields" in r["note"]
    assert report(admin, max_age="1d")["state"] == "fresh"


@pytest.mark.integration
def test_only_the_owner_and_approvers_see_runs(served):  # noqa: F811
    admin = served["admin"]
    load(admin)
    with psycopg.connect(admin, autocommit=True) as c:
        # another graph nobody approved for
        c.execute("INSERT INTO governed_ontology.load_run (graph, trigger, status) VALUES ('payroll', 'cron', 'failed')")
    d = Data(admin, "shopgraph")
    assert [g["graph"] for g in d.loads()["graphs"]] == ["shopgraph", "payroll"]
    assert [g["graph"] for g in d.loads("reviewer")["graphs"]] == ["shopgraph"]  # its approver, not payroll's
    assert d.loads("sales")["graphs"] == []
    assert Data(served["nina"], "shopgraph").loads()["graphs"] == []
    with pytest.raises(DashboardError, match="permission denied"):
        Data(served["nina"], "shopgraph").loads("reviewer")
    with psycopg.connect(served["nina"], autocommit=True) as c:
        assert c.execute("SELECT count(*) FROM governed_ontology.load_run").fetchone()[0] == 0
        for write in ("INSERT INTO governed_ontology.load_run (graph, trigger) VALUES ('shopgraph', 'cron')",
                      "UPDATE governed_ontology.load_run SET error = 'x'", "DELETE FROM governed_ontology.load_run"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                c.execute(write)
    out = CliRunner().invoke(main, ["load-history", "--dsn", served["nina"], "--graph", "shopgraph", "--json"])
    seen = json.loads(out.output)[0]
    assert (seen["state"], seen["runs"], seen["last_success"]) == ("unknown", [], None)
    assert "no load runs" in CliRunner().invoke(main, ["load-history", "--dsn", served["nina"]]).output


@pytest.mark.integration
def test_installing_governance_later_opens_the_history_to_approvers(database):
    with db.connect(database) as conn:
        runs.ensure(conn)  # a load --spec before `ontology install`
        assert not conn.execute("SELECT count(*) FROM pg_policy WHERE polname = 'load_run_read'").fetchone()[0]
        governance.install(conn)
        assert conn.execute("SELECT count(*) FROM pg_policy WHERE polname = 'load_run_read'").fetchone()[0] == 1


@pytest.mark.integration
def test_first_loads_of_several_graphs_can_start_together(database):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from governed_ontology.loader import ensure_load_log
    start = Barrier(8)

    def one(i):
        with db.connect(database) as conn:
            start.wait()
            if i % 2:
                runs.ensure(conn)
            else:
                with conn.transaction():
                    ensure_load_log(conn)
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, range(8)))  # raises what a thread raised
    with db.connect(database) as conn:
        assert conn.execute("SELECT count(*) FROM pg_tables WHERE schemaname = 'governed_ontology'").fetchone()[0] == 2


@pytest.mark.integration
def test_a_load_that_cannot_be_recorded_still_loads(served):  # noqa: F811
    admin = served["admin"]
    load(admin)
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("ALTER TABLE governed_ontology.load_run DROP COLUMN run_by, DROP COLUMN trigger")
        before = c.execute("SELECT count(*) FROM governed_ontology.load_log").fetchone()[0]
        assert "not in the run history" in load(admin).output
        assert c.execute("SELECT count(*) FROM governed_ontology.load_log").fetchone()[0] == before + 1


@pytest.mark.integration
def test_load_history_prints_the_schedule_and_the_runs(served):  # noqa: F811
    admin = served["admin"]
    load(admin, "--scheduled-by", "0 2 * * *", "--time-zone", "UTC", "--max-age", "1d")
    load(admin, "--spec", __file__, ok=False)
    out = CliRunner().invoke(main, ["load-history", "--dsn", admin]).output
    assert "shopgraph: fresh (max age 1d)" in out and "schedule 0 2 * * * (UTC), next run 2" in out
    assert "succeeded" in out and "failed" in out
    only = CliRunner().invoke(main, ["load-history", "--dsn", admin, "--failed"]).output
    assert "failed" in only and "succeeded" not in only
    bad = CliRunner().invoke(main, ["load", "--dsn", admin, "--source", admin, "--graph", "shopgraph", "--max-age", "soon"])
    assert bad.exit_code == 2 and "--max-age" in bad.output


@pytest.mark.integration
def test_dashboard_serves_loads_and_the_static_copy_names_one_graph(served, running, tmp_path):  # noqa: F811
    admin = served["admin"]
    load(admin, "--scheduled-by", "0 2 * * *", "--max-age", "1d")
    with psycopg.connect(admin, autocommit=True) as c:
        c.execute("INSERT INTO governed_ontology.load_run (graph, trigger, status) VALUES ('payroll', 'cron', 'failed')")
    assert call(running + "/api/loads")[0] == 403  # no page header
    code, body = call(running + "/api/loads", {"X-Governed-Ontology": "1"})
    first = json.loads(body)["graphs"][0]
    assert code == 200 and first["graph"] == "shopgraph" and first["state"] == "fresh" and first["last_run"]["seconds"] > 0
    code, body = call(running + "/api/loads?role=sales", {"X-Governed-Ontology": "1"})
    assert code == 200 and json.loads(body)["graphs"] == []
    export(admin, "shopgraph", str(tmp_path / "site"))
    data = tmp_path / "site" / "data"
    assert not (data / "loads.json").exists()  # the login's view, with every error, is not in the copy
    assert json.loads((data / "loads-sales.json").read_text(encoding="utf-8"))["graphs"] == []
    scenarios = tmp_path / "sc.json"
    scenarios.write_text(json.dumps([{"title": "t", "cypher": "MATCH (c:Customers) RETURN c.name",
                                      "runs": [{"role": "reviewer"}]}]), encoding="utf-8")
    export(admin, "shopgraph", str(tmp_path / "site"), str(scenarios))
    text = (data / "loads-reviewer.json").read_text(encoding="utf-8")
    assert "shopgraph" in text and "payroll" not in text
