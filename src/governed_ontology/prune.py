"""Retention: delete past versions that no kept instant needs.

What is kept is a set of time ranges. A closed version goes when it was valid in none of them, so an
instant inside a kept range is read as before, and nothing is copied. There are two ways to say what to keep:

* a cutoff (``before``): everything from it on;
* a policy: every load of the last days, then one load a day, then one a month.

Tagged instants are kept in both. A load is kept with the time until the next load, because the graph does
not change in between (with ``valid_from`` it may, and those changes are kept too).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

import psycopg
from psycopg.types.multirange import Multirange
from psycopg.types.range import Range

from . import instants
from .dialect import Dialect, detect
from .policy import qi
from .status import _human

PRUNE_LOG = """
CREATE SCHEMA IF NOT EXISTS governed_ontology;
CREATE TABLE IF NOT EXISTS governed_ontology.prune_log (
  graph text NOT NULL,
  before timestamptz NOT NULL,
  pruned_by text NOT NULL DEFAULT current_user,
  pruned_at timestamptz NOT NULL DEFAULT now(),
  counts jsonb NOT NULL
);
"""

FOREVER = timedelta.max


@dataclass(frozen=True)
class Policy:
    """How long to keep every load, then one a day, then one a month. None: that step keeps nothing."""

    keep_all: timedelta
    keep_daily: timedelta | None = None
    keep_monthly: timedelta | None = None

    def __post_init__(self) -> None:
        steps = [("--keep-all", self.keep_all), ("--keep-daily", self.keep_daily), ("--keep-monthly", self.keep_monthly)]
        given = [(n, v) for n, v in steps if v is not None]
        for (a, x), (b, y) in zip(given, given[1:]):
            if y <= x:
                raise ValueError(f"{b} must be longer than {a}: both count back from now")

    def __str__(self) -> str:
        parts = [f"every load for {_human(self.keep_all)}"]
        for what, v in (("one a day", self.keep_daily), ("one a month", self.keep_monthly)):
            if v is not None:
                parts.append(f"{what} for good" if v == FOREVER else f"{what} up to {_human(v)}")
        return ", ".join(parts)


@dataclass
class Plan:
    """What a prune keeps: loads by why they are kept, and the time ranges that follow."""

    before: datetime  # nothing valid from here on is deleted
    loads: dict[datetime, str | None]  # load instant -> all, daily, monthly, tagged, or None: not kept
    ranges: list[tuple[datetime | None, datetime | None]]  # kept, half-open
    policy: str | None = None

    @property
    def multirange(self) -> Multirange:
        return Multirange([Range(a, b, "[)") for a, b in self.ranges])


class Pruned(dict):
    """Deleted versions per label, with the plan and the loads that can no longer be read whole."""

    plan: Plan
    lost: list[datetime]


def _ago(now: datetime, d: timedelta) -> datetime:
    try:
        return now - d
    except OverflowError:
        return datetime.min.replace(tzinfo=UTC)


def make_plan(loads: list[datetime], pins: list[datetime], now: datetime, before: datetime | None = None,
              policy: Policy | None = None, zone: tzinfo = UTC) -> Plan:
    """What to keep of loads (in order), by a cutoff or by a policy. The last load is always kept."""
    kept: dict[datetime, str | None] = dict.fromkeys(loads)

    def load_at(t: datetime) -> datetime | None:
        return max((l for l in loads if l <= t), default=None)

    if policy is not None:
        before = _ago(now, policy.keep_all)
        if (held := load_at(before)) is not None:
            before = held  # the state at the start of the window is that of the load before it
        daily = _ago(now, policy.keep_daily) if policy.keep_daily else before
        monthly = _ago(now, policy.keep_monthly) if policy.keep_monthly else daily
        last: dict[Any, datetime] = {}
        for l in loads:
            local = l.astimezone(zone)
            if daily <= l < before:
                last["daily", local.date()] = l
            elif monthly <= l < daily:
                last["monthly", local.year, local.month] = l
        for key, l in last.items():
            kept[l] = key[0]
    assert before is not None
    for l in loads:
        if l >= before:
            kept[l] = "all"
    if loads:
        kept[loads[-1]] = kept[loads[-1]] or "all"
    for p in pins:
        if (held := load_at(p)) is not None and kept[held] is None:
            kept[held] = "tagged"
    ranges: list[tuple[datetime | None, datetime | None]] = [(before, None)]
    for l, after in zip(loads, [*loads[1:], None]):
        if kept[l]:
            ranges.append((l, after))
    ranges += [(p, p + timedelta(microseconds=1)) for p in pins if load_at(p) is None]
    return Plan(before, kept, ranges, str(policy) if policy else None)


def plan_for(conn: psycopg.Connection, graph: str, before: datetime | None, policy: Policy | None,
             zone: tzinfo = UTC, now: datetime | None = None) -> Plan:
    if (before is None) == (policy is None):
        raise ValueError("give a cutoff or a policy, one of the two")
    if before is not None and before.tzinfo is None:
        raise ValueError("before must be timezone-aware")
    has_log = conn.execute("SELECT to_regclass('governed_ontology.load_log') IS NOT NULL").fetchone()[0]
    loads = [t for (t,) in conn.execute("SELECT DISTINCT as_of FROM governed_ontology.load_log WHERE graph = %s ORDER BY as_of",
                                        (graph,))] if has_log else []
    if policy is not None and not loads:
        raise ValueError(f"{graph} has no recorded load to keep one a day or a month of")
    now = now or conn.execute("SELECT now()").fetchone()[0]
    return make_plan(loads, instants.pins(conn, graph), now, before, policy, zone)


def _lost(conn: psycopg.Connection, graph: str) -> Multirange:
    return conn.execute("SELECT governed_ontology.lost(%s)", (graph,)).fetchone()[0] if instants.installed(conn) else Multirange()


def _in(ranges: Multirange, t: datetime) -> bool:
    return any(t in r for r in ranges)


def finish(conn: psycopg.Connection, graph: str, plan: Plan, counts: dict[str, int], gone: Multirange, apply: bool) -> Pruned:
    """The result, and with apply its record; gone: when the deleted versions were valid."""
    earlier = _lost(conn, graph)
    out = Pruned(counts)
    out.plan = plan
    out.lost = [l for l in plan.loads if _in(gone, l) and not _in(earlier, l)]
    if apply:
        conn.execute(PRUNE_LOG)
        if not conn.execute("SELECT EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = 'governed_ontology.prune_log'::regclass "
                            "AND attname = 'lost')").fetchone()[0]:
            conn.execute("ALTER TABLE governed_ontology.prune_log ADD COLUMN lost tstzmultirange, ADD COLUMN policy text")
        conn.execute("INSERT INTO governed_ontology.prune_log (graph, before, counts, lost, policy) "
                     "VALUES (%s, %s, %s::jsonb, %s::tstzmultirange, %s)",
                     (graph, plan.before, json.dumps(counts), gone, plan.policy))
    return out


def prune(conn: psycopg.Connection, graph: str, before: datetime | None = None, apply: bool = False,
          dialect: Dialect | None = None, policy: Policy | None = None, zone: tzinfo = UTC,
          now: datetime | None = None) -> Pruned:
    """Closed versions valid in no kept range, per label, and edges into such vertex versions.

    Without apply, only counts them. With apply, deletes them in one transaction under the load
    lock and records the run in governed_ontology.prune_log. Open versions are never deleted.
    """
    d = dialect or detect(conn, graph)
    vt = f"{d.prop('_valid_to')}::timestamptz"
    # a version that ends as it starts was never visible: an empty range overlaps nothing
    valid = f"tstzrange(least({d.prop('_valid_from')}::timestamptz, {vt}), {vt})"
    counts: dict[str, int] = {}
    if apply:
        instants.ensure(conn)
    with conn.transaction(force_rollback=not apply):
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || %s))", (graph,))
        plan = plan_for(conn, graph, before, policy, zone, now)
        ended = f"{vt} IS NOT NULL AND NOT {valid} && %s::tstzmultirange"
        conn.execute("CREATE TEMP TABLE governed_ontology_gone (r tstzmultirange) ON COMMIT DROP")
        conn.execute(f"CREATE TEMP TABLE governed_ontology_pruned (id {d.gid}) ON COMMIT DROP")
        pruned_vertices = False
        analyzed = False
        for name, edge in d.labels(conn, graph):  # every label, retired ones too, vertices first
            t = f"{qi(graph)}.{qi(name)}"
            if edge and pruned_vertices and not analyzed:
                conn.execute("CREATE INDEX ON governed_ontology_pruned (id)")
                conn.execute("ANALYZE governed_ontology_pruned")  # temp tables get no statistics on their own
                analyzed = True
            keep_ids = "" if edge else ", ids AS (INSERT INTO governed_ontology_pruned SELECT id FROM d)"
            n = conn.execute(
                f"WITH d AS (DELETE FROM {t} WHERE {ended} RETURNING id, {valid} AS r){keep_ids}, "
                "g AS (INSERT INTO governed_ontology_gone SELECT range_agg(r) FROM d HAVING count(*) > 0) "
                "SELECT count(*) FROM d", (plan.multirange,)).fetchone()[0]
            if edge and pruned_vertices:
                # one join per end, not an OR inside EXISTS: an OR makes every edge scan the deleted ids
                for end in ("start_id", "end_id"):
                    n += conn.execute(
                        f"DELETE FROM {t} e USING governed_ontology_pruned p "
                        f"WHERE e.{end} {d.eq} p.id").rowcount
            if not edge and n:
                pruned_vertices = True
            if n:
                counts[name] = n
        gone = conn.execute("SELECT coalesce(range_agg(x), '{}') FROM governed_ontology_gone, unnest(r) x").fetchone()[0]
        out = finish(conn, graph, plan, counts, gone, apply)
    return out


def lost_loads(conn: psycopg.Connection, graph: str) -> tuple[list[datetime], int]:
    """The loads that prune left incomplete, and how many loads there are, for the login that loads."""
    loads = [t for (t,) in conn.execute("SELECT as_of FROM governed_ontology.load_log WHERE graph = %s ORDER BY as_of", (graph,))]
    if instants.installed(conn):
        can = conn.execute("SELECT has_function_privilege('governed_ontology.lost(text)', 'EXECUTE') "
                           "AND (to_regclass('governed_ontology.prune_log') IS NULL "
                           "OR has_table_privilege('governed_ontology.prune_log', 'SELECT'))").fetchone()[0]
        gone = _lost(conn, graph) if can else Multirange()
        return [l for l in loads if _in(gone, l)], len(loads)
    before = last_prune(conn, graph)
    return [l for l in loads if before is not None and l < before], len(loads)


def last_prune(conn: psycopg.Connection, graph: str) -> datetime | None:
    if not conn.execute("SELECT to_regclass('governed_ontology.prune_log')").fetchone()[0]:
        return None
    return conn.execute("SELECT max(before) FROM governed_ontology.prune_log WHERE graph = %s", (graph,)).fetchone()[0]

