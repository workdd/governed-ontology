"""Is a graph's data fresh: the last load, its version, and what is waiting to be applied or loaded."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import psycopg

_UNITS = {"m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def parse_age(text: str) -> timedelta:
    """30m, 6h, 1d or 2w."""
    m = re.fullmatch(r"\s*(\d+)\s*([mhdw])\s*", text or "")
    if not m or int(m.group(1)) == 0:
        raise ValueError(f"{text!r} is not a duration such as 30m, 6h, 1d or 2w")
    return timedelta(**{_UNITS[m.group(2)]: int(m.group(1))})


@dataclass
class Status:
    graph: str
    now: datetime
    last_load: dict[str, Any] | None = None
    applied_version: int | None = None
    certified_waiting: int | None = None  # certified, not applied yet
    problems: list[str] = field(default_factory=list)  # each one makes the check fail
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _exists(conn: psycopg.Connection, table: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL", (table,)).fetchone()[0]


def check(conn: psycopg.Connection, graph: str, max_age: timedelta | None = None) -> Status:
    """The graph's freshness. Problems: never loaded, last load older than max_age (by when it ran),
    or a version applied after the last load, whose labels and policy that data was not loaded under."""
    st = Status(graph, conn.execute("SELECT now()").fetchone()[0])
    if _exists(conn, "governed_ontology.apply_log"):
        st.applied_version = conn.execute(
            "SELECT max(version) FROM governed_ontology.apply_log WHERE graph = %s", (graph,)).fetchone()[0]
    if _exists(conn, "governed_ontology.ontology_version"):
        row = conn.execute("SELECT version FROM governed_ontology.ontology_version "
                           "WHERE graph = %s AND status = 'certified'", (graph,)).fetchone()
        if row and (st.applied_version is None or row[0] > st.applied_version):
            st.certified_waiting = row[0]
            st.notes.append(f"v{row[0]} is certified and waits for `apply`")
    row = conn.execute(
        "SELECT as_of, loaded_at, loaded_by, ontology_version, stats FROM governed_ontology.load_log "
        "WHERE graph = %s ORDER BY as_of DESC LIMIT 1", (graph,)).fetchone() if _exists(
        conn, "governed_ontology.load_log") else None
    if row is None:
        st.problems.append(f"{graph} was never loaded")
        _failed_run(conn, st, None)
        return st
    st.last_load = dict(zip(("as_of", "loaded_at", "loaded_by", "ontology_version", "stats"), row))
    age = st.now - row[1]
    if max_age is not None and age > max_age:
        st.problems.append(f"the last load ran {_human(age)} ago, more than {_human(max_age)}")
    if row[3] is None:
        st.notes.append("the last load ran with a spec file, not an applied version; "
                        "whether it matches the applied version is not checked")
    if st.applied_version is not None and row[3] is not None and row[3] != st.applied_version:
        st.problems.append(f"v{st.applied_version} was applied after the last load (v{row[3]}); load again")
    _failed_run(conn, st, row[1])
    from .prune import lost_loads
    lost, loads = lost_loads(conn, graph)
    if lost:
        st.notes.append(f"versions were pruned: {len(lost)} of {loads} loads can no longer be read whole, "
                        f"the latest of them {lost[-1].isoformat()}")
    if (row[4] or {}).get("recovered"):
        st.notes.append("the last load was recorded afterwards from the graph store (neo4j or memgraph): it committed there "
                        "but not in the load log, so its counts are unknown")
    fallback = (row[4] or {}).get("valid_from_fallback")
    if fallback:
        st.notes.append(f"the last load started some versions at the load time instead of valid_from: {fallback}")
    dangling = {k: v for k, v in ((row[4] or {}).get("dangling_edges") or {}).items() if v}
    if dangling:
        st.notes.append(f"the last load skipped edges whose end was not found: {dangling}")
    return st


def _failed_run(conn: psycopg.Connection, st: Status, since: datetime | None) -> None:
    """Note why the data is as old as it is, when the latest run after the last load did not finish."""
    from . import runs
    run = runs.latest(conn, st.graph)
    if run and run["status"] in ("failed", "interrupted") and (since is None or run["started_at"] > since):
        st.notes.append(f"the latest load run, started {run['started_at'].isoformat()}, {run['status']}: {run['error']}")


def _human(d: timedelta) -> str:
    """2d 3h, 5h 12m, 7m, 40s."""
    s = int(d.total_seconds())
    days, hours, minutes = s // 86400, s % 86400 // 3600, s % 3600 // 60
    if days:
        return f"{days}d {hours}h" if hours else f"{days}d"
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    return f"{minutes}m" if minutes else f"{s}s"
