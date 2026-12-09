"""Find relations the source schema does not declare as foreign keys.

Two kinds of candidate, both checked against the data:

* ``name_rule``: the column name points at a table, e.g. ``product_id`` or
  ``product`` for ``products.id``. Accepted when enough of its values exist in
  the target key.
* ``value_only``: the name says nothing, but the values are contained in a
  key of the same type category. Such containment is often a coincidence
  (small integers fit many keys), so these are accepted only when a judge,
  usually an LLM, says the columns mean the same thing.

Every accepted relation becomes an edge label carrying its evidence, so the
approver of the ontology version decides with the numbers in front of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import psycopg

from .introspect import ForeignKey, Table, edge_name
from .policy import qi
from .spec import Label, Spec

COMPARABLE = {"N", "S", "U", "D"}  # numeric, string, uuid, date/time

# Types whose values compare equal in SQL and also serialize to the same graph
# key in the loader. Anything else must match the parent key type exactly, so
# that e.g. integer 1 and double 1.0 (equal in SQL, different keys in the graph)
# or date and time (no equality operator) never become candidates.
_FAMILIES = {
    "smallint": "int", "integer": "int", "bigint": "int",
    "text": "text", "character varying": "text",
}


# Fractional numbers become JSON floats in the graph, so distinct source values
# can collapse into one key and attach a child to the wrong parent.
_NO_KEY = ("numeric", "real", "double precision")


def key_compatible(child_type: str, parent_type: str) -> bool:
    def family(t: str) -> str:
        return _FAMILIES.get(re.sub(r"\(.*\)", "", t).strip(), t)
    if any(re.sub(r"\(.*\)", "", t).strip() in _NO_KEY for t in (child_type, parent_type)):
        return False
    return family(child_type) == family(parent_type)


@dataclass
class Candidate:
    child: str
    column: str
    parent: str
    parent_key: str
    method: str  # name_rule | value_only
    distinct: int = 0
    contained: int = 0
    verdict: "Verdict | None" = None
    accepted: bool = False
    reason: str = ""

    @property
    def inclusion(self) -> float:
        return self.contained / self.distinct if self.distinct else 0.0

    def evidence(self) -> dict[str, Any]:
        ev: dict[str, Any] = {
            "method": self.method,
            "inclusion": round(self.inclusion, 4),
            "values_checked": self.distinct,
        }
        if self.verdict:
            ev.update(
                {"judge": self.verdict.judge, "confidence": self.verdict.confidence, "reason": self.verdict.reason}
            )
        return ev

    def __str__(self) -> str:
        state = "accepted" if self.accepted else f"rejected ({self.reason})"
        return (f"{self.child}.{self.column} -> {self.parent}.{self.parent_key} "
                f"[{self.method}, inclusion {self.inclusion:.0%} of {self.distinct}] {state}")


@dataclass
class Verdict:
    related: bool
    confidence: float
    reason: str
    judge: str
    failed: bool = False  # not judged (error, refusal, no answer); reason is ours, not the model's


class Judge(Protocol):
    def judge(self, candidate: Candidate, child: Table, parent: Table, samples: list[str] | None) -> Verdict: ...


@dataclass
class Options:
    threshold: float = 0.95  # share of distinct child values found in the parent key
    min_distinct: int = 3  # value_only candidates need at least this many distinct values
    sample: int = 10000  # distinct child values checked per candidate
    min_confidence: float = 0.5
    judge: Judge | None = None
    send_samples: bool = False  # send example values to the judge; off by default
    candidates: list[Candidate] = field(default_factory=list)


def singular(name: str) -> str:
    if name.endswith("ies"):
        return name[:-3] + "y"
    if name.endswith(("ses", "xes", "ches", "shes")):
        return name[:-2]
    if name.endswith("s") and not name.endswith("ss"):
        return name[:-1]
    return name


def name_matches(column: str, parent: str, key: str) -> bool:
    col, key = column.lower(), key.lower()
    stems = {parent.lower(), singular(parent.lower())}
    forms = set()
    for stem in stems:
        forms |= {f"{stem}_{key}", f"{stem}{key}", stem, f"{stem}_ref", f"{stem}_no", f"{stem}_code"}
    return col in forms


def _declared(tables: dict[str, Table]) -> set[tuple[str, str]]:
    return {(t.name, fk.columns[0]) for t in tables.values() for fk in t.foreign_keys if len(fk.columns) == 1}


def find_candidates(tables: dict[str, Table]) -> list[Candidate]:
    declared = _declared(tables)
    parents = [t for t in tables.values() if len(t.primary_key) == 1]
    out: list[Candidate] = []
    for child in tables.values():
        if not child.primary_key:
            continue
        for col in child.columns:
            if (child.name, col) in declared:
                continue
            typ, cat = child.column_types.get(col, ("", ""))
            if cat not in COMPARABLE:
                continue
            in_pk = col in child.primary_key
            for parent in parents:
                key = parent.primary_key[0]
                if in_pk and parent.name == child.name:
                    continue  # a key compared with itself
                if not key_compatible(typ, parent.column_types.get(key, ("", ""))[0]):
                    continue
                method = "name_rule" if name_matches(col, parent.name, key) else "value_only"
                # A single-column primary key (usually "id") is contained in many
                # other keys by coincidence. Columns of a composite key, as in a
                # junction table, stay eligible; a lone key only by name.
                if in_pk and len(child.primary_key) == 1 and method != "name_rule":
                    continue
                out.append(Candidate(child.name, col, parent.name, key, method))
    return out


def measure(conn: psycopg.Connection, schema: str, c: Candidate, sample: int) -> None:
    row = conn.execute(
        f"""
        WITH s AS (SELECT DISTINCT {qi(c.column)} AS v FROM {qi(schema)}.{qi(c.child)}
                   WHERE {qi(c.column)} IS NOT NULL LIMIT %s)
        SELECT count(*),
               count(*) FILTER (WHERE EXISTS (SELECT 1 FROM {qi(schema)}.{qi(c.parent)} p
                                              WHERE p.{qi(c.parent_key)} = s.v))
        FROM s
        """,
        (sample,),
    ).fetchone()
    c.distinct, c.contained = int(row[0]), int(row[1])


def samples(conn: psycopg.Connection, schema: str, c: Candidate, n: int = 5) -> list[str]:
    rows = conn.execute(
        f"SELECT DISTINCT {qi(c.column)}::text FROM {qi(schema)}.{qi(c.child)} "
        f"WHERE {qi(c.column)} IS NOT NULL LIMIT %s",
        (n,),
    ).fetchall()
    return [r[0] for r in rows]


def infer(conn: psycopg.Connection, schema: str, tables: dict[str, Table], opts: Options) -> list[Candidate]:
    """Measure every candidate and decide which ones become relations."""
    cands = find_candidates(tables)
    for c in cands:
        try:
            with conn.transaction():  # a savepoint: one failed query must not end the run
                measure(conn, schema, c, opts.sample)
        except psycopg.Error as e:
            c.reason = f"could not compare: {type(e).__name__}"
            continue
        if c.distinct == 0:
            c.reason = "no values"
        elif c.inclusion < opts.threshold:
            c.reason = f"inclusion below {opts.threshold:.0%}"
        elif c.method == "name_rule":
            c.accepted = True
        elif c.distinct < opts.min_distinct:
            c.reason = f"fewer than {opts.min_distinct} distinct values"
        elif opts.judge is None:
            c.reason = "needs a judge (--llm)"
        else:
            ex = samples(conn, schema, c) if opts.send_samples else None
            c.verdict = opts.judge.judge(c, tables[c.child], tables[c.parent], ex)
            if c.verdict.related and c.verdict.confidence >= opts.min_confidence:
                c.accepted = True
            else:
                # model text stays in the evidence only, not in logs
                c.reason = (f"judge: {c.verdict.reason}" if c.verdict.failed
                            else f"judge: not related (confidence {c.verdict.confidence:.2f})")

    # one target per column: keep the best accepted candidate
    best: dict[tuple[str, str], Candidate] = {}
    rank = {"name_rule": 2, "value_only": 1}
    for c in cands:
        if not c.accepted:
            continue
        k = (c.child, c.column)
        cur = best.get(k)
        score = (rank[c.method], c.verdict.confidence if c.verdict else 1.0, c.inclusion)
        if cur is None or score > (rank[cur.method], cur.verdict.confidence if cur.verdict else 1.0, cur.inclusion):
            if cur:
                cur.accepted, cur.reason = False, f"another target fits better ({c.parent})"
            best[k] = c
        else:
            c.accepted, c.reason = False, f"another target fits better ({cur.parent})"
    opts.candidates = cands
    return cands


def add_to_spec(spec: Spec, tables: dict[str, Table], cands: list[Candidate]) -> list[str]:
    """Add accepted candidates as edge labels. Returns the new label names."""
    by_table = {l.table: l for l in spec.vertices()}
    added: list[str] = []
    for c in cands:
        if not c.accepted:
            continue
        child, parent = by_table.get(c.child), by_table.get(c.parent)
        if not child or not parent:
            continue
        name = edge_name(c.child, ForeignKey("inferred", [c.column], c.parent, [c.parent_key]))
        while name in spec.labels:
            name += "_"
        spec.labels[name] = Label(
            name=name,
            kind="edge",
            table=c.child,
            readers=list(child.readers),
            from_label=child.name,
            to_label=parent.name,
            from_columns=list(child.key),
            to_columns=[c.column],
            inferred=c.evidence(),
        )
        added.append(name)
    spec.validate()
    return added


def describe(table: Table) -> str:
    cols = []
    for col in table.columns:
        typ = table.column_types.get(col, ("?", ""))[0]
        pk = " primary key" if col in table.primary_key else ""
        note = f" -- {table.comments[col]}" if col in table.comments else ""
        cols.append(f"  {col} {typ}{pk}{note}")
    return f"table {table.name}\n" + "\n".join(cols)
