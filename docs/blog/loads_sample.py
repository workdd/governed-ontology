"""Sample answers for the Loads section of the Pages copy, in the shape of governed_ontology.runs.report.

The demo's copy is exported as reader roles, and readers do not see load runs, so build.py puts these
in their place. Everything here is made up: names, times, counts and errors. Addresses come from
192.0.2.0/24, the block reserved for documentation (RFC 5737). The output is the same on every build.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime, timedelta
from typing import Any

from governed_ontology.cron import Cron
from governed_ontology.runs import FAILURES, RECENT
from governed_ontology.status import _human, parse_age

NOW = datetime(2026, 12, 22, 0, 49, 10, tzinfo=UTC)
TIMEOUT = 'connection failed: connection to server at "192.0.2.12", port 5432 failed: timeout expired'
GONE = "the source changed under the applied spec, nothing was loaded: "
COLUMN_GONE = GONE + "Orders reads shop.orders.customer_id, which is gone"
TABLE_GONE = GONE + "Shipments reads supply.shipments, which is gone"


def _run(n: int, start: datetime, seconds: float, rows: int, changes: tuple[int, int], schedule: str | None,
         max_age: str | None, error: str | None = None) -> dict[str, Any]:
    created, closed = changes
    return {"id": n, "started_at": start, "finished_at": start + timedelta(seconds=seconds),
            "status": "failed" if error else "succeeded", "trigger": "cron" if schedule else "manual", "run_by": "loader",
            "schedule": schedule, "time_zone": "UTC" if schedule else None, "max_age": max_age,
            "as_of": None if error else start, "ontology_version": 3 if schedule else 1,
            "rows_read": None if error else rows, "versions_created": None if error else created,
            "versions_closed": None if error else closed, "error": error, "seconds": seconds}


def _report(graph: str, runs: list[dict[str, Any]]) -> dict[str, Any]:
    """The report of runs given oldest first."""
    runs = runs[::-1]
    last = runs[0]
    success = next(r["started_at"] for r in runs if r["status"] == "succeeded")
    limit, schedule = last["max_age"], last["schedule"]
    return {"graph": graph, "now": NOW,
            "state": "unknown" if limit is None else "stale" if NOW - success > parse_age(limit) else "fresh",
            "max_age": limit, "last_success": success, "age": _human(NOW - success), "schedule": schedule,
            "time_zone": last["time_zone"], "next_run": Cron(schedule).next(NOW) if schedule else None,
            "missed": None, "note": None, "last_run": last, "runs": runs[:RECENT],
            "failures": [r for r in runs if r["status"] == "failed"][:FAILURES]}


def _own(graph: str, instants: list[str]) -> dict[str, Any]:
    """Monthly runs of the demo's own graph: one for each load the demo shows. One failed, and was started again by hand."""
    runs: list[dict[str, Any]] = []
    for i, at in enumerate(sorted(datetime.fromisoformat(t) for t in instants)):
        start, took, schedule = at.astimezone(UTC) + timedelta(hours=1, minutes=30), round(3 + 0.2 * i, 1), "30 1 1 * *"
        again: dict[str, Any] = {"ontology_version": None}
        if i == max(len(instants) - 3, 1):
            runs.append(_run(len(runs) + 1, start, 10.0, 0, (0, 0), schedule, "32d", TIMEOUT))
            start, again = start + timedelta(minutes=50), again | {"trigger": "manual", "schedule": None, "time_zone": None}
        runs.append(_run(len(runs) + 1, start, took, 80 + 12 * i, (18, 3), schedule, "32d") | {"as_of": at} | again)
    return _report(graph, runs)


def loads(graph: str | None = None, instants: list[str] | None = None) -> dict[str, Any]:
    """What /api/loads answers the login that loads: for the demo's own graph at its loads' instants, and for made-up ones."""
    rng = random.Random(7)

    def series(first: datetime, step: timedelta, count: int, seconds: tuple[float, float], rows: int, schedule: str,
               max_age: str, errors: dict[int, tuple[float, str]]) -> list[dict[str, Any]]:
        """Runs that take from seconds[0] to seconds[1], growing, except the failed ones in errors."""
        out = []
        for i in range(count):
            took, error = errors.get(i, (None, None))
            if took is None:
                took = round((seconds[0] + (seconds[1] - seconds[0]) * i / max(count - 1, 1)) * rng.uniform(0.9, 1.1), 1)
            read = int(rows * (1 + 0.01 * i))
            created = rng.randint(read // 900, read // 300)
            out.append(_run(i + 1, first + i * step, took, read, (created, rng.randint(created // 4, created // 2)),
                            schedule, max_age, error))
        return out

    hour, day = timedelta(hours=1), timedelta(days=1)
    own = [_own(graph, instants)] if graph and instants else []
    return {"viewing_as": None, "graphs": own + [r for r in [
        _report("shopgraph", series(datetime(2026, 12, 20, 19, 0, 2, tzinfo=UTC), hour, 30, (32, 58), 182_000, "0 * * * *",
                                    "2h", {10: (10.0, TIMEOUT), 20: (1.2, COLUMN_GONE)})),
        _report("partsgraph", series(datetime(2026, 11, 1, 3, 30, 1, tzinfo=UTC), 7 * day, 8, (48, 64), 410_000,
                                     "30 3 * * 0", "8d", {3: (10.0, TIMEOUT)})),
        _report("supplygraph", series(datetime(2026, 12, 8, 2, 0, 1, tzinfo=UTC), day, 14, (95, 140), 730_000, "0 2 * * *",
                                      "26h", {12: (5.0, TABLE_GONE), 13: (5.0, TABLE_GONE)})),
        _report("trialgraph", [_run(1, datetime(2026, 12, 18, 20, 0, 0, tzinfo=UTC), 2.1, 1_240, (1_240, 0), None, None)]),
    ] if r["graph"] != graph]}
