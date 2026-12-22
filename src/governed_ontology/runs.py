"""Every run of ``load``, failed ones too, and what the runs say about a graph's schedule.

``load_log`` gets a row when a load commits, in the load's own transaction, and decides the next load's
valid time. ``load_run`` is for people: each run of the ``load`` command has a row from the moment it
starts, so a load that failed, or whose process was killed, is visible in the database.

governed-ontology does not run loads by itself. The scheduler that does (a Kubernetes CronJob, cron, a
systemd timer) passes its schedule with ``load --scheduled-by``, and the run records it; the next run
and a missed one are worked out from that.

A run's error can name source tables and columns, so readers of a graph do not see its runs: only the
owner of the table (the login that loads), superusers, and the graph's approvers do, by row-level security.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Any

import click
import psycopg

from . import db
from .cron import Cron, zone_of
from .loader import LoadStats, ensure_load_log
from .status import _human, parse_age

LOAD_RUN = """
CREATE SCHEMA IF NOT EXISTS governed_ontology;
CREATE TABLE IF NOT EXISTS governed_ontology.load_run (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  graph text NOT NULL,
  started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  finished_at timestamptz,
  status text NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'succeeded', 'failed')),
  trigger text NOT NULL CHECK (trigger IN ('manual', 'cron')),
  run_by text NOT NULL DEFAULT current_user,
  schedule text,
  time_zone text,
  max_age text,
  as_of timestamptz,
  ontology_version int,
  rows_read bigint,
  versions_created bigint,
  versions_closed bigint,
  error text
);
CREATE INDEX IF NOT EXISTS load_run_graph ON governed_ontology.load_run (graph, id DESC);
ALTER TABLE governed_ontology.load_run ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON governed_ontology.load_run FROM PUBLIC;
"""

# may_approve looks at the certified version first; version 0 never exists, so a graph without one has no approver
POLICY = """
DROP POLICY IF EXISTS load_run_read ON governed_ontology.load_run;
CREATE POLICY load_run_read ON governed_ontology.load_run FOR SELECT
  USING (governed_ontology.may_approve(graph, 0, current_user));
GRANT SELECT ON governed_ontology.load_run TO PUBLIC;
"""

LOCK_CLASS = 0x676F6C72  # "golr": a run holds advisory lock (this, its id) until its process ends
LATE = timedelta(minutes=10)  # a scheduled run may start this much after its time before it counts as missed
RECENT = 30
FAILURES = 10
_COLUMNS = ("id", "started_at", "finished_at", "status", "trigger", "run_by", "schedule", "time_zone", "max_age", "as_of",
            "ontology_version", "rows_read", "versions_created", "versions_closed", "error")


def _exists(conn: psycopg.Connection, table: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"governed_ontology.{table}",)).fetchone()[0]


def _policy_missing(conn: psycopg.Connection) -> bool:
    return conn.execute(
        "SELECT to_regprocedure('governed_ontology.may_approve(text, int, name)') IS NOT NULL AND NOT EXISTS ("
        "SELECT 1 FROM pg_policy WHERE polname = 'load_run_read' "
        "AND polrelid = to_regclass('governed_ontology.load_run')) AND EXISTS ("  # only its owner may add one
        "SELECT 1 FROM pg_class WHERE oid = to_regclass('governed_ontology.load_run') "
        "AND pg_has_role(relowner, 'USAGE'))").fetchone()[0]


def ensure(conn: psycopg.Connection, create: bool = True) -> None:
    """Create load_run, and let approvers read it once the governance functions exist.

    Changes nothing when both are there, so a load takes no lock that readers of the table wait for.
    With create false (`ontology install`), a missing table is left to the first load, whose login must own it.
    """
    with conn.transaction():
        missing = not _exists(conn, "load_run")
        if (missing and not create) or (not missing and not _policy_missing(conn)):
            return
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.tables'))")
        if missing:
            ensure_load_log(conn)  # here in a short transaction, not in the first load's long one
            conn.execute(LOAD_RUN)
        if _policy_missing(conn):
            conn.execute(POLICY)


def error_text(e: BaseException) -> str:
    """What load_run keeps of an error: no credentials, no source values, at most 500 characters."""
    if isinstance(e, click.ClickException):
        text = e.message
    elif isinstance(e, psycopg.Error):
        text = e.diag.message_primary or str(e)  # the detail of a database error can quote a row
    elif isinstance(e, KeyboardInterrupt | SystemExit):
        text = "stopped before it finished"
    else:
        text = getattr(e, "without_values", None) or str(e)
    text = " ".join(text.split()) or type(e).__name__
    text = re.sub(r"\S*:\S*@", "***@", text)  # user:password@host
    text = re.sub(r"(?i)(password\s*=\s*)('[^']*'|\S+)", r"\1***", text)
    return text if len(text) <= 500 else text[:499] + "…"


@dataclass
class Run:
    id: int | None = None  # None: the run could not be recorded
    ontology_version: int | None = None
    stats: LoadStats | None = None


@contextmanager
def record(conn: psycopg.Connection, dsn: str, graph: str, schedule: str | None = None, time_zone: str | None = None,
           max_age: str | None = None, warn: Callable[[str], None] = lambda text: None) -> Iterator[Run]:
    """Record the load in the with block as one run. A run that cannot be recorded warns and still loads."""
    run = Run()
    try:
        ensure(conn)
        with conn.transaction():
            run.id = conn.execute(
                "INSERT INTO governed_ontology.load_run (graph, trigger, schedule, time_zone, max_age) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (graph, "cron" if schedule else "manual", schedule, time_zone, max_age)).fetchone()[0]
            # held by the session until the process ends, so a killed run is told from a running one
            conn.execute("SELECT pg_advisory_lock(%s, (%s %% 2147483648)::int)", (LOCK_CLASS, run.id))
    except psycopg.Error as e:
        run.id = None
        warn(f"this load is not in the run history: {error_text(e)}")
    try:
        yield run
    except BaseException as e:
        _finish(conn, dsn, run, "failed", error_text(e), warn)
        raise
    _finish(conn, dsn, run, "succeeded", None, warn)


def _finish(conn: psycopg.Connection, dsn: str, run: Run, status: str, error: str | None,
            warn: Callable[[str], None]) -> None:
    if run.id is None:
        return
    s = run.stats
    counts = (s.as_of, s.rows_read, sum(s.created.values()),
              sum(s.closed.values()) + sum(s.retired.values())) if s else (None,) * 4

    def write(c: psycopg.Connection) -> None:
        with c.transaction():
            c.execute("UPDATE governed_ontology.load_run SET finished_at = clock_timestamp(), status = %s, error = %s, "
                      "ontology_version = %s, as_of = %s, rows_read = %s, versions_created = %s, versions_closed = %s "
                      "WHERE id = %s", (status, error, run.ontology_version, *counts, run.id))
            c.execute("SELECT pg_advisory_unlock(%s, (%s %% 2147483648)::int)", (LOCK_CLASS, run.id))
    try:  # best effort: the load itself has committed or failed by now, and its outcome must not change
        try:
            write(conn)
        except psycopg.OperationalError:  # the load may have failed because this connection was lost
            with db.connect(dsn, connect_timeout=5) as again:
                write(again)
    except psycopg.Error as e:
        warn(f"the end of this load is not in the run history: {error_text(e)}")


# ---------------------------------------------------------------- reading

# a run whose session is gone without having written its end was killed; a standby does not see the primary's locks
_RUNS = f"""
SELECT r.id, r.started_at, r.finished_at,
  CASE WHEN r.status = 'running' AND NOT pg_is_in_recovery() AND NOT EXISTS (
    SELECT 1 FROM pg_locks l WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 2
      AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
      AND l.classid = {LOCK_CLASS}::oid AND l.objid = (r.id %% 2147483648)::oid)
    THEN 'interrupted' ELSE r.status END AS status,
  r.trigger, r.run_by, r.schedule, r.time_zone, r.max_age, r.as_of, r.ontology_version, r.rows_read,
  r.versions_created, r.versions_closed, r.error
FROM governed_ontology.load_run r WHERE r.graph = %s"""


def _readable(conn: psycopg.Connection, table: str) -> bool:
    return _exists(conn, table) and conn.execute(
        "SELECT has_table_privilege(%s, 'SELECT')", (f"governed_ontology.{table}",)).fetchone()[0]


def _runs(conn: psycopg.Connection, graph: str, limit: int, only: str = "") -> list[dict[str, Any]]:
    out = []
    for row in conn.execute(f"SELECT * FROM ({_RUNS}) x {only} ORDER BY id DESC LIMIT %s", (graph, limit)):
        r = dict(zip(_COLUMNS, row))
        r["seconds"] = (r["finished_at"] - r["started_at"]).total_seconds() if r["finished_at"] else None
        if r["status"] == "interrupted":
            r["error"] = "no result was recorded: the process was killed, or lost the database"
        out.append(r)
    return out


def latest(conn: psycopg.Connection, graph: str) -> dict[str, Any] | None:
    """The graph's latest run the current role may see."""
    return next(iter(_runs(conn, graph, 1)), None) if _readable(conn, "load_run") else None


def graphs(conn: psycopg.Connection) -> list[str]:
    """Graphs with loads the current role may see, leaving out names that only a mistyped load ever used."""
    names: set[str] = set()
    if _readable(conn, "load_run"):
        names |= {g for (g,) in conn.execute("SELECT DISTINCT graph FROM governed_ontology.load_run "
                                             "WHERE status = 'succeeded' OR trigger = 'cron'")}
        if _readable(conn, "apply_log"):
            names |= {g for (g,) in conn.execute("SELECT DISTINCT graph FROM governed_ontology.load_run "
                                                 "WHERE graph IN (SELECT graph FROM governed_ontology.apply_log)")}
    if _readable(conn, "load_log"):  # loads from before runs were recorded
        names |= {g for (g,) in conn.execute("SELECT DISTINCT graph FROM governed_ontology.load_log")}
    return sorted(names)


def _due_after(cron: Cron, started: datetime, zone: tzinfo) -> datetime | None:
    """The run due after the one that started then. The database's clock may be behind the scheduler's, so a
    start just before a slot is that slot's own run."""
    due = cron.next(started, zone)
    following = cron.next(due, zone) if due else None
    if following and due - started <= min(timedelta(minutes=1), (following - due) / 2):
        return following
    return due


def _on_time(cron: Cron, started: datetime, zone: tzinfo) -> bool:
    slot = cron.next(started - LATE, zone)
    return slot is not None and slot <= started + timedelta(minutes=1)


def report(conn: psycopg.Connection, graph: str, limit: int = RECENT, max_age: str | None = None) -> dict[str, Any]:
    """A graph's schedule, freshness and latest runs, newest first, as the current role may see them.

    max_age is used when no run recorded one. state is fresh, stale (older than the max age, or every run
    failed), or unknown: no max age, or nothing this role may see.
    """
    now = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    has_runs = _readable(conn, "load_run")
    runs = _runs(conn, graph, limit) if has_runs else []
    failures = _runs(conn, graph, FAILURES, "WHERE status IN ('failed', 'interrupted')") if has_runs else []
    # the schedule is what the latest scheduled run was started with
    planned = next(iter(_runs(conn, graph, 1, "WHERE schedule IS NOT NULL")), None) if has_runs else None
    # freshness counts from the start of the last load that committed, as `status` does
    last = conn.execute("SELECT max(loaded_at) FROM governed_ontology.load_log WHERE graph = %s",
                        (graph,)).fetchone()[0] if _readable(conn, "load_log") else None
    if has_runs and (ok := _runs(conn, graph, 1, "WHERE status = 'succeeded'")):
        last = max(last, ok[0]["started_at"]) if last else ok[0]["started_at"]

    # the max age too, so taking it off the scheduler takes effect; with no scheduled run, the latest one given
    limits = planned or (next(iter(_runs(conn, graph, 1, "WHERE max_age IS NOT NULL")), None) if has_runs else None)
    max_age = (limits and limits["max_age"]) or max_age
    if last is None:
        state = "stale" if any(r["status"] != "running" for r in runs) else "unknown"
    elif max_age is None:
        state = "unknown"
    else:
        state = "stale" if now - last > parse_age(max_age) else "fresh"

    next_run, missed, note = None, None, None
    if planned:
        try:
            cron, zone = Cron(planned["schedule"]), zone_of(planned["time_zone"])
            due = _due_after(cron, planned["started_at"], zone)
            if not planned["time_zone"] and not _on_time(cron, planned["started_at"], zone):
                raise ValueError("runs do not start when the schedule says in UTC; record its --time-zone")
            # one that still runs holds back the next (the chart's CronJobs do not overlap)
            if due is not None and due + LATE < now and planned["status"] != "running":
                missed = due.astimezone(now.tzinfo)
            next_run = cron.next(now, zone)
            next_run = next_run and next_run.astimezone(now.tzinfo)  # as the database shows every other time
        except ValueError as e:
            note = f"the next run is not known: {e}"
    return {"graph": graph, "now": now, "state": state, "max_age": max_age, "last_success": last,
            "age": _human(now - last) if last else None,
            "schedule": planned["schedule"] if planned else None,
            "time_zone": (planned["time_zone"] or "UTC") if planned else None,
            "next_run": next_run, "missed": missed, "note": note, "last_run": runs[0] if runs else None,
            "runs": runs, "failures": failures}


def _t(v: datetime | None) -> str:
    return v.strftime("%Y-%m-%d %H:%M:%S%z") if v else "-"


def render(r: dict[str, Any], failed: bool = False) -> str:
    """A report as text."""
    limit = f"max age {r['max_age']}" if r["max_age"] else "no max age recorded"
    out = [f"{r['graph']}: {r['state']} ({limit}), last success "
           + (f"{_t(r['last_success'])} ({r['age']} ago)" if r["last_success"] else "none seen")]
    if r["schedule"]:
        out.append(f"  schedule {r['schedule']} ({r['time_zone']}), next run {_t(r['next_run']) if r['next_run'] else 'unknown'}")
    else:
        out.append("  schedule unknown: no run was started with --scheduled-by")
    if r["missed"]:
        out.append(f"  MISSED: no run since the one due {_t(r['missed'])}")
    if r["note"]:
        out.append(f"  note: {r['note']}")
    for x in r["failures"] if failed else r["runs"]:
        took = f"{x['seconds']:.1f}s" if x["seconds"] is not None else "-"
        counts = (f"read {x['rows_read']}, created {x['versions_created']}, closed {x['versions_closed']}"
                  if x["rows_read"] is not None else "")
        out.append(f"  {_t(x['started_at'])}  {x['status']:11} {x['trigger']:6} {took:>8}  {x['error'] or counts}")
    return "\n".join(out)
