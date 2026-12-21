"""Find relations the source schema does not declare as foreign keys.

Two kinds of candidate, both checked against the data:

* ``name_rule``: the column name fits one of the schema's naming conventions
  (:class:`Naming`), e.g. ``cust_no`` for ``tb_customer.no`` under the pattern
  ``{table}_{key}`` and the alias ``cust``. The conventions are not built in:
  they come from the spec, a file, or an LLM that read the schema. Accepted
  when enough of its values exist in the target key.
* ``value_only``: the name says nothing, but the values are contained in a
  key of the same type category. Such containment is often a coincidence
  (small integers fit many keys), so these are accepted only when a judge,
  usually an LLM, says the columns mean the same thing.
* ``llm_proposed``: an LLM read the schema and proposed the relation. Real
  schemas rarely follow naming conventions (prefixes, abbreviations, code
  tables, business keys), so this finds what naming patterns cannot. The parent side
  may be a primary key, a unique key or a composite key. Every proposal is
  still checked against the data and kept only above the inclusion threshold.
* ``vector``: a ``value_only`` pair that a local embedding model (:mod:`.vector`) finds more similar
  than the average pair, whose parent key is not a dense integer range. No LLM is involved; the
  similarity and the containment both go into the evidence for the reviewer.

Every accepted relation becomes an edge label carrying its evidence, so the
approver of the ontology version decides with the numbers in front of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Protocol

import psycopg

from . import mariadb, source
from .introspect import ForeignKey, Table, edge_name, link_name
from .policy import qi
from .spec import Label, Spec

COMPARABLE = {"N", "S", "U", "D"}  # numeric, string, uuid, date/time

# Types whose values compare equal in SQL and also serialize to the same graph
# key in the loader. Anything else must match the parent key type exactly, so
# that e.g. integer 1 and double 1.0 (equal in SQL, different keys in the graph)
# or date and time (no equality operator) never become candidates.
_FAMILIES = {
    "smallint": "int", "integer": "int", "bigint": "int",
    # char(n) too: the loader drops its padding, so 'A  ' in a char(3) key and 'A' in a varchar column
    # become the same graph key, and measure() compares them the same way
    "text": "text", "character varying": "text", "character": "text", "bpchar": "text",
}


# Fractional numbers become JSON floats in the graph, so distinct source values
# can collapse into one key and attach a child to the wrong parent.
_NO_KEY = ("numeric", "real", "double precision")


def _base(t: str) -> str:
    return re.sub(r"\(.*\)", "", t).strip()


def key_compatible(child_type: str, parent_type: str) -> bool:
    def family(t: str) -> str:
        return _FAMILIES.get(_base(t), t)
    if any(_base(t) in _NO_KEY for t in (child_type, parent_type)):
        return False
    return family(child_type) == family(parent_type)


def is_padded(typ: str) -> bool:
    """char(n): PostgreSQL pads its values with spaces that are not part of the value."""
    return _base(typ) in ("character", "bpchar")


@dataclass
class Candidate:
    child: str
    column: str
    parent: str
    parent_key: str
    method: str  # name_rule | value_only | llm_proposed | vector
    distinct: int = 0
    contained: int = 0
    verdict: Verdict | None = None
    accepted: bool = False
    reason: str = ""
    columns: list[str] = field(default_factory=list)  # child columns; [column] when empty
    parent_columns: list[str] = field(default_factory=list)  # parent key columns; [parent_key] when empty
    proposed: Verdict | None = None  # an LLM proposal that agrees with a rule candidate
    pattern: str = ""  # the naming pattern a name_rule candidate fits
    target_key_from_data: bool = False  # the parent key was found in the data (keys_from_data), not declared
    vec: Any = None  # vector.Score of a value_only pair, when --vector scored it
    z: float | None = None  # its similarity's distance from the mean of all scored pairs, in standard deviations
    embedder: str = ""

    def __post_init__(self) -> None:
        self.columns = list(self.columns) or [self.column]
        self.parent_columns = list(self.parent_columns) or [self.parent_key]

    @property
    def pair(self) -> tuple[str, tuple[str, ...], str, tuple[str, ...]]:
        return self.child, tuple(self.columns), self.parent, tuple(self.parent_columns)

    @property
    def inclusion(self) -> float:
        return self.contained / self.distinct if self.distinct else 0.0

    def evidence(self) -> dict[str, Any]:
        ev: dict[str, Any] = {
            "method": self.method,
            "inclusion": round(self.inclusion, 4),
            "values_checked": self.distinct,
        }
        if self.pattern:
            ev["pattern"] = self.pattern
        if self.target_key_from_data:
            ev["target_key"] = "from data, not declared"
        if self.method == "vector" and self.vec is not None:
            ev.update({"similarity": self.vec.similarity, "name_similarity": self.vec.name_similarity,
                       "value_similarity": self.vec.value_similarity, "embedder": self.embedder})
            if self.z is not None:
                ev["z"] = round(self.z, 2)
        v = self.verdict or self.proposed
        if v:
            ev.update({"judge": v.judge, "confidence": v.confidence, "reason": v.reason})
        if self.proposed and self.method != "llm_proposed":
            ev["also_proposed_by_llm"] = True
        return ev

    def __str__(self) -> str:
        state = "accepted" if self.accepted else f"rejected ({self.reason})"
        sim = f", similarity {self.vec.similarity:.2f}" if self.method == "vector" and self.vec is not None else ""
        return (f"{self.child}.{'+'.join(self.columns)} -> {self.parent}.{'+'.join(self.parent_columns)} "
                f"[{self.method}, inclusion {self.inclusion:.0%} of {self.distinct}{sim}] {state}")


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
class Proposal:
    columns: list[str]
    parent: str
    parent_columns: list[str]
    confidence: float
    reason: str


class Proposer(Protocol):
    """Reads a table among all tables and proposes relations from it to the others."""
    name: str

    def propose(self, child: Table, tables: dict[str, Table],
                samples: dict[str, list[str]] | None) -> list[Proposal]: ...


@dataclass
class Options:
    threshold: float = 0.95  # share of distinct child values found in the parent key
    min_distinct: int = 3  # value_only candidates need at least this many distinct values
    sample: int = 10000  # distinct child values checked per candidate
    min_confidence: float = 0.5
    judge: Judge | None = None
    naming: Naming | None = None  # the only source of name candidates
    proposer: Proposer | None = None  # --llm-propose: an LLM proposes candidates; no value_only scan
    send_samples: bool = False  # send example values to the LLM; off by default
    vector: Any = None  # a vector.Embedder: --vector scores value_only pairs locally
    vector_min_z: float = 0.0  # a vector pair must be at least this far above the mean similarity
    vector_min_distinct: int = 1
    vector_max_density: float = 0.5  # an integer parent key filling this share of its range proves nothing
    errors: list[str] = field(default_factory=list)
    candidates: list[Candidate] = field(default_factory=list)


_PLACEHOLDER = re.compile(r"\{(\w*)\}")
_PATTERN_TEXT = re.compile(r"^[A-Za-z0-9_{}]+$")


@dataclass
class Naming:
    """A schema's naming conventions: the only source of name candidates.

    * ``table_prefixes``: removed from a table name to get its stem (``tb_customer`` -> ``customer``).
    * ``column_patterns``: how a referencing column is named, with ``{table}`` (a stem or alias of
      the referenced table) and ``{key}`` (its key column), e.g. ``{table}_{key}`` or ``{table}_cd``.
    * ``aliases``: other stems of a table, such as a singular form or an abbreviation
      (``cust`` -> ``tb_customer``). Nothing is singularized or abbreviated by code.

    A pattern without ``{table}``, such as ``{key}``, only matches a key name that exactly one table
    has as its key, so ``id`` never points at every table that has an ``id``.
    """
    table_prefixes: list[str] = field(default_factory=list)
    column_patterns: list[str] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)
    by: str = ""  # who wrote it: "llm:<model>", "file", or empty

    def __bool__(self) -> bool:
        return bool(self.column_patterns)

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> Naming:
        d = d or {}
        return cls(table_prefixes=[str(x) for x in d.get("table_prefixes") or []],
                   column_patterns=[str(x) for x in d.get("column_patterns") or []],
                   aliases={str(k): str(v) for k, v in (d.get("aliases") or {}).items()},
                   by=str(d.get("by") or ""))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"table_prefixes": list(self.table_prefixes),
                               "column_patterns": list(self.column_patterns),
                               "aliases": dict(sorted(self.aliases.items()))}
        if self.by:
            out["by"] = self.by
        return out

    def cleaned(self, tables: dict[str, Table]) -> tuple[Naming, list[str]]:
        """Drop entries that cannot work on these tables; say what was dropped."""
        dropped: list[str] = []
        pats = []
        for p in dict.fromkeys(self.column_patterns):
            names = _PLACEHOLDER.findall(p)
            if not _PATTERN_TEXT.match(p) or not names or set(names) - {"table", "key"} \
                    or p.count("{") != len(names) or p.count("}") != len(names):
                dropped.append(f"pattern {p!r}: use letters, digits, _ and the placeholders {{table}}, {{key}}")
            else:
                pats.append(p)
        aliases = {}
        lower = {t.lower(): t for t in tables}
        # a table outside the default schema can also be named without its schema, when no other has that name
        bare: dict[str, list[str]] = {}
        for key, t in tables.items():
            bare.setdefault(t.relname.lower(), []).append(key)
        for b, keys in bare.items():
            if len(keys) == 1:
                lower.setdefault(b, keys[0])
        for a, t in self.aliases.items():
            if t.lower() not in lower:
                dropped.append(f"alias {a!r}: unknown table {t!r}")
            elif not a.strip():
                dropped.append(f"alias for {t!r} is empty")
            else:
                aliases[a] = lower[t.lower()]
        prefixes = [x for x in dict.fromkeys(self.table_prefixes) if x]
        return Naming(prefixes, pats, aliases, self.by), dropped

    def stems(self, table: str, relname: str | None = None) -> set[str]:
        """Stems of a table: its name (relname, without a schema) less a prefix, and its aliases."""
        t, r = table.lower(), (relname or table).lower()
        out = {r}
        out |= {r[len(p):] for p in self.table_prefixes if r.startswith(p.lower()) and len(r) > len(p)}
        out |= {a.lower() for a, target in self.aliases.items() if target.lower() == t}
        return out

    def match(self, column: str, table: str, key: str, key_is_unique_name: bool,
              relname: str | None = None) -> str | None:
        """The pattern the column fits as a reference to table.key, if any."""
        col, k = column.lower(), key.lower()
        for p in self.column_patterns:
            pl = p.lower()
            if "{table}" in pl:
                if any(pl.replace("{table}", s).replace("{key}", k) == col for s in self.stems(table, relname)):
                    return p
            elif key_is_unique_name and pl.replace("{key}", k) == col:
                return p
        return None


def _declared(tables: dict[str, Table]) -> set[tuple[str, str]]:
    return {(t.name, fk.columns[0]) for t in tables.values() for fk in t.foreign_keys if len(fk.columns) == 1}


def _declared_sets(tables: dict[str, Table]) -> set[tuple[str, tuple[str, ...]]]:
    return {(t.name, tuple(fk.columns)) for t in tables.values() for fk in t.foreign_keys}


def find_candidates(tables: dict[str, Table], naming: Naming | None = None,
                    value_only: bool = True) -> list[Candidate]:
    """Name candidates from ``naming``, and value-only candidates for the rest.

    Without naming there are no name candidates at all.
    """
    naming = naming or Naming()
    declared = _declared(tables)
    parents = [t for t in tables.values() if len(t.primary_key) == 1]
    # single-column unique keys other than the primary key
    unique = [(t, k[0]) for t in tables.values() for k in t.unique_keys if len(k) == 1 and k != t.primary_key]
    key_owners: dict[str, int] = {}
    # a unique key found only in the data (keys_from_data) does not make its table the owner of a key name: a side
    # table with one row per parent row has a distinct copy of the parent's key, and `{key}` would point at it
    for _t, k in [(p, p.primary_key[0]) for p in parents] + [(t, k) for t, k in unique if k not in t.data_key_columns]:
        key_owners[k.lower()] = key_owners.get(k.lower(), 0) + 1
    out: list[Candidate] = []
    # a child without a primary key (a junction table) still references other tables;
    # add_to_spec maps it to an edge between two of them
    for child in tables.values():
        for col in child.columns:
            if (child.name, col) in declared:
                continue
            typ, cat = child.column_types.get(col, ("", ""))
            if cat not in COMPARABLE:
                continue
            in_pk = col in child.primary_key
            lone_key = in_pk and len(child.primary_key) == 1
            for parent in parents:
                key = parent.primary_key[0]
                if in_pk and parent.name == child.name:
                    continue  # a key compared with itself
                if not key_compatible(typ, parent.column_types.get(key, ("", ""))[0]):
                    continue
                # a lone key only fits a pattern naming the table, or two such tables would point at each other
                pattern = naming.match(col, parent.name, key, key_owners.get(key.lower()) == 1 and not lone_key,
                                       parent.relname)
                if pattern is None and lone_key:
                    continue  # "id" is contained in many other keys by coincidence
                if pattern is None and not value_only:
                    continue
                method = "name_rule" if pattern else "value_only"
                out.append(Candidate(child.name, col, parent.name, key, method, pattern=pattern or ""))
            for parent, key in unique:
                if parent.name == child.name:
                    continue
                if not key_compatible(typ, parent.column_types.get(key, ("", ""))[0]):
                    continue
                pattern = naming.match(col, parent.name, key, key_owners.get(key.lower()) == 1 and not lone_key
                                       and key not in parent.data_key_columns, parent.relname)
                if pattern:
                    out.append(Candidate(child.name, col, parent.name, key, "name_rule", pattern=pattern))
    return out


def check_proposal(p: Proposal, child: Table, tables: dict[str, Table]) -> tuple[Candidate | None, str]:
    """Turn a proposal into a candidate, or say why it cannot be one."""
    parent = tables.get(p.parent)
    if parent is None:
        return None, f"unknown table {p.parent}"
    if not p.columns or len(p.columns) != len(p.parent_columns):
        return None, "column counts differ"
    if any(c not in child.columns for c in p.columns) or any(c not in parent.columns for c in p.parent_columns):
        return None, "unknown column"
    # the parent side must identify one row; reorder the pairs to the key's column order
    pairs = dict(zip(p.parent_columns, p.columns))
    key = next((k for k in parent.keys if set(k) == set(p.parent_columns) and len(k) == len(pairs)), None)
    if key is None:
        return None, f"{p.parent}.{'+'.join(p.parent_columns)} is not a primary or unique key"
    cols = [pairs[k] for k in key]
    if child.name == parent.name and cols == key:
        return None, "a key compared with itself"
    for c, k in zip(cols, key):
        if not key_compatible(child.column_types.get(c, ("", ""))[0], parent.column_types.get(k, ("", ""))[0]):
            return None, f"types of {c} and {k} do not match"
    return Candidate(child.name, cols[0], parent.name, key[0], "llm_proposed",
                     columns=cols, parent_columns=list(key)), ""


def proposed_candidates(conn: psycopg.Connection, schema: str, tables: dict[str, Table],
                        opts: Options) -> list[Candidate]:
    out: list[Candidate] = []
    declared = _declared_sets(tables)
    for child in tables.values():
        ex = None
        if opts.send_samples:
            ex = {c: column_samples(conn, *child.source(schema), c) for c in child.columns}
        try:
            proposals = opts.proposer.propose(child, tables, ex)
        except Exception as e:  # noqa: BLE001 - one table's failure must not end the run
            msg = str(e) if isinstance(e, RuntimeError) else type(e).__name__
            opts.errors.append(f"{child.name}: proposer failed ({msg})")
            continue
        for p in proposals:
            c, why = check_proposal(p, child, tables)
            if c is None:
                bad = Candidate(child.name, (p.columns or ["?"])[0], p.parent, (p.parent_columns or ["?"])[0],
                                "llm_proposed", columns=p.columns or ["?"], parent_columns=p.parent_columns or ["?"])
                bad.reason = f"proposal rejected: {why}"
                out.append(bad)
                continue
            if (c.child, tuple(c.columns)) in declared:
                continue
            c.verdict = Verdict(True, p.confidence, p.reason, opts.proposer.name)
            out.append(c)
    return out


def _from(schema: str, tables: dict[str, Table] | None, name: str, conn=None) -> str:
    """The SQL name of a table key: a table outside the default schema has its own."""
    t = (tables or {}).get(name)
    s, rel = t.source(schema) if t else (schema, name)
    return f"{source.qi(conn, s)}.{source.qi(conn, rel)}"


def measure(conn: psycopg.Connection, schema: str, c: Candidate, sample: int,
            tables: dict[str, Table] | None = None) -> None:
    """Count the distinct child values and how many of them the parent key has.

    With ``tables``, a pair where either side is char(n) is compared without the padding, the way the
    loader builds graph keys: ``'A  '`` in a char(3) key matches ``'A'`` in a varchar column, and
    ``'A '`` in a varchar column matches nothing. Only the child value is cast, so the parent key's
    index still serves the lookup.

    An empty or whitespace-only string in a string column is not a value, as NULL is not: an export that
    writes ``''`` for "none" would otherwise match a key that has ``''`` too.
    """
    def padded(table: str, col: str) -> bool:
        t = (tables or {}).get(table)
        return bool(t) and is_padded(t.column_types.get(col, ("", ""))[0])

    def string(table: str, col: str) -> bool:
        t = (tables or {}).get(table)
        return bool(t) and t.column_types.get(col, ("", ""))[1] == "S"

    if source.is_mariadb(conn):
        sql = mariadb.measure_sql(_from(schema, tables, c.child, conn), c.columns, _from(schema, tables, c.parent, conn),
                                  c.parent_columns, [string(c.child, col) or string(c.parent, k)
                                                     for col, k in zip(c.columns, c.parent_columns)],
                                  [string(c.child, col) for col in c.columns])
        row = conn.execute(sql, (sample,)).fetchone()
        c.distinct, c.contained = int(row[0]), int(row[1] or 0)
        return

    def match(i: int, col: str, k: str) -> str:
        if padded(c.parent, k):
            if padded(c.child, col):
                return f"p.{qi(k)} = s.v{i}"  # char = char ignores the padding on both sides
            # bpchar equality ignores trailing spaces, but the loader keeps them in a varchar value
            return f"p.{qi(k)} = s.v{i}::bpchar AND s.v{i}::text NOT LIKE '%% '"
        if padded(c.child, col):
            return f"p.{qi(k)} = s.v{i}::text"  # ::text drops the padding
        return f"p.{qi(k)} = s.v{i}"

    sel = ", ".join(f"{qi(col)} AS v{i}" for i, col in enumerate(c.columns))
    notnull = " AND ".join(f"{qi(col)} IS NOT NULL" + (f" AND {qi(col)}::text ~ '[^[:space:]]'"
                                                        if string(c.child, col) else "") for col in c.columns)
    cond = " AND ".join(match(i, col, k) for i, (col, k) in enumerate(zip(c.columns, c.parent_columns)))
    # EXISTS in a WHERE clause is a semi-join, which the planner can hash when the key has no index (a key found
    # in the data); inside count(*) FILTER it ran once per value, scanning the parent table each time
    row = conn.execute(
        f"""
        WITH s AS MATERIALIZED (SELECT DISTINCT {sel} FROM {_from(schema, tables, c.child)} WHERE {notnull} LIMIT %s)
        SELECT (SELECT count(*) FROM s),
               (SELECT count(*) FROM s WHERE EXISTS (SELECT 1 FROM {_from(schema, tables, c.parent)} p WHERE {cond}))
        """,
        (sample,),
    ).fetchone()
    c.distinct, c.contained = int(row[0]), int(row[1])


def column_samples(conn: psycopg.Connection, schema: str, table: str, column: str, n: int = 5) -> list[str]:
    sql = (mariadb.samples_sql(schema, table, column) if source.is_mariadb(conn) else
           f"SELECT DISTINCT left({qi(column)}::text, 40) FROM {qi(schema)}.{qi(table)} "
           f"WHERE {qi(column)} IS NOT NULL LIMIT %s")
    try:
        with conn.transaction():
            rows = conn.execute(sql, (n,)).fetchall()
    except source.errors():
        return []
    return [r[0] for r in rows]


def samples(conn: psycopg.Connection, schema: str, c: Candidate, n: int = 5,
            tables: dict[str, Table] | None = None) -> list[str]:
    t = (tables or {}).get(c.child)
    s, rel = t.source(schema) if t else (schema, c.child)
    return column_samples(conn, s, rel, c.column, n)


NOT_CHECKED = "needs a judge (--llm); values not checked"
SAME_ROW_MAX = 0.5  # a self-reference that equals its own row's key at least this often is a copy of the key


VALUES_FOR_TEXT = 200  # distinct values read per column for its value text


def column_values(conn: psycopg.Connection, schema: str, table: str, column: str, n: int = VALUES_FOR_TEXT) -> list[str]:
    """Up to n distinct values of a column as text, in order (char(n) padding dropped)."""
    if source.is_mariadb(conn):
        sql = (f"SELECT DISTINCT LEFT(CAST({mariadb.qi(column)} AS CHAR), 40) AS v FROM {mariadb.qi(schema)}."
               f"{mariadb.qi(table)} WHERE {mariadb.qi(column)} IS NOT NULL ORDER BY v LIMIT %s")
    else:
        sql = (f"SELECT DISTINCT left({qi(column)}::text, 40) AS v FROM {qi(schema)}.{qi(table)} "
               f"WHERE {qi(column)} IS NOT NULL ORDER BY v LIMIT %s")
    try:
        with conn.transaction():
            rows = conn.execute(sql, (n,)).fetchall()
    except source.errors():
        return []
    return [str(r[0]) for r in rows if str(r[0]).strip()]  # blank strings are not values, as in measure()


def score_pairs(conn: psycopg.Connection, schema: str, tables: dict[str, Table], pairs: list[Candidate],
                opts: Options) -> None:
    """Set vec and z on each pair: the similarity of the child column and the parent key."""
    from . import vector  # noqa: PLC0415

    if not pairs:
        return
    prefixes = opts.naming.table_prefixes if opts.naming else []
    texts: dict[tuple[str, str], tuple[str, str]] = {}
    for c in pairs:
        for table, col in ((c.child, c.column), (c.parent, c.parent_key)):
            if (table, col) in texts:
                continue
            t = tables[table]
            stem = t.relname
            for p in prefixes:
                if stem.lower().startswith(p.lower()) and len(stem) > len(p):
                    stem = stem[len(p):]
                    break
            values = column_values(conn, *t.source(schema), col)
            texts[(table, col)] = (vector.name_text(stem, col, t.comments.get(col, "")),
                                   vector.value_text(t.column_types.get(col, ("", ""))[1], values))
    sides = vector.embed_sides(opts.vector, texts)
    for c in pairs:
        c.vec = vector.score(sides[(c.child, c.column)], sides[(c.parent, c.parent_key)])
        c.embedder = opts.vector.name
    sims = [c.vec.similarity for c in pairs]
    if len(sims) >= 10:  # too few pairs for a mean to say anything: no floor
        mean = sum(sims) / len(sims)
        sd = (sum((x - mean) ** 2 for x in sims) / len(sims)) ** 0.5
        for c in pairs:
            c.z = (c.vec.similarity - mean) / sd if sd else 0.0


def key_density(conn: psycopg.Connection, schema: str, tables: dict[str, Table], table: str, key: str) -> float | None:
    """Distinct values of an integer key over the size of its range; None when it cannot be read."""
    t = tables[table]
    s, rel = t.source(schema)
    q = (lambda n: mariadb.qi(n)) if source.is_mariadb(conn) else qi
    try:
        with conn.transaction():
            n, lo, hi = conn.execute(f"SELECT COUNT(DISTINCT {q(key)}), MIN({q(key)}), MAX({q(key)}) "
                                     f"FROM {q(s)}.{q(rel)}").fetchone()
    except source.errors():
        return None
    if not n:
        return None
    return int(n) / (int(hi) - int(lo) + 1)


def same_row_share(conn: psycopg.Connection, schema: str, tables: dict[str, Table], table: str, column: str,
                   key: str) -> float | None:
    """Of the rows where the column has a value (not NULL, not blank), the share where it equals the row's own key.

    A column that repeats its own row's key (a second id, a copy kept by an export) is contained in the key, but it
    points at its own row, which a reference to another row of the same table does not do. None when unreadable.
    """
    t = tables[table]
    s, rel = t.source(schema)
    text = t.column_types.get(column, ("", ""))[1] == "S"
    if source.is_mariadb(conn):
        q = mariadb.qi
        eq = f"BINARY {q(column)} = BINARY {q(key)}"
        blank = f" AND {q(column)} REGEXP '[^[:space:]]'" if text else ""
    else:
        q = qi
        eq = f"{q(column)}::text = {q(key)}::text"
        blank = f" AND {q(column)}::text ~ '[^[:space:]]'" if text else ""
    try:
        with conn.transaction():
            n, same = conn.execute(f"SELECT COUNT(*), SUM(CASE WHEN {eq} THEN 1 ELSE 0 END) FROM {q(s)}.{q(rel)} "
                                   f"WHERE {q(column)} IS NOT NULL{blank}").fetchone()
    except source.errors():
        return None
    return int(same or 0) / int(n) if n else None


def _vector_rejects(conn: psycopg.Connection, schema: str, tables: dict[str, Table], c: Candidate, opts: Options,
                    densities: dict[tuple[str, str], float | None]) -> str:
    """Why a measured value_only pair above the threshold is not a vector candidate; empty when it is."""
    if c.z is not None and c.z < opts.vector_min_z:
        return f"similarity {c.vec.similarity:.2f} not above the others (z {c.z:.2f} < {opts.vector_min_z})"
    if c.distinct < opts.vector_min_distinct:
        return f"fewer than {opts.vector_min_distinct} distinct values"
    if tables[c.parent].column_types.get(c.parent_key, ("", ""))[1] == "N":
        k = (c.parent, c.parent_key)
        if k not in densities:
            densities[k] = key_density(conn, schema, tables, *k)
        d = densities[k]
        if d is None or d >= opts.vector_max_density:
            return (f"{c.parent}.{c.parent_key} fills {d:.0%} of its range, so containment proves little"
                    if d is not None else f"could not read the range of {c.parent}.{c.parent_key}")
    return ""


def infer(conn: psycopg.Connection, schema: str, tables: dict[str, Table], opts: Options) -> list[Candidate]:
    """Measure every candidate and decide which ones become relations."""
    cands = find_candidates(tables, opts.naming, value_only=opts.proposer is None or opts.vector is not None)
    if opts.proposer is not None:
        by_pair = {c.pair: c for c in cands}
        for p in proposed_candidates(conn, schema, tables, opts):
            same = by_pair.get(p.pair)
            if same is not None:
                same.proposed = p.verdict  # rule and model agree; keep the rule candidate
            else:
                cands.append(p)
                by_pair[p.pair] = p
    if opts.vector is not None:
        score_pairs(conn, schema, tables, [c for c in cands if c.method == "value_only"], opts)
    densities: dict[tuple[str, str], float | None] = {}
    for c in cands:
        parent = tables.get(c.parent)
        c.target_key_from_data = bool(parent) and bool(set(c.parent_columns) & parent.data_key_columns)
        if c.reason.startswith("proposal rejected"):
            continue
        if c.method == "value_only" and opts.judge is None and c.vec is None:
            # only a judge can accept it, so its values are not read: on keyless or large tables this check was
            # most of the run, for candidates that were all rejected
            c.reason = NOT_CHECKED
            continue
        try:
            with conn.transaction():  # a savepoint: one failed query must not end the run
                measure(conn, schema, c, opts.sample, tables)
        except source.errors() as e:
            c.reason = f"could not compare: {type(e).__name__}"
            continue
        if c.distinct == 0:
            c.reason = "no values"
        elif c.inclusion < opts.threshold:
            c.reason = f"inclusion below {opts.threshold:.0%}"
        elif c.child == c.parent and len(c.columns) == 1 and (why := _copies_own_key(conn, schema, tables, c)):
            c.reason = why
        elif c.method == "name_rule":
            c.accepted = True
        elif c.method == "llm_proposed":
            if c.verdict.confidence >= opts.min_confidence:
                c.accepted = True
            else:
                c.reason = f"proposal confidence {c.verdict.confidence:.2f} below {opts.min_confidence}"
        elif c.vec is not None and not (why := _vector_rejects(conn, schema, tables, c, opts, densities)):
            c.method, c.accepted = "vector", True
        elif c.vec is not None and opts.judge is None:
            c.reason = f"vector: {why}"
        elif c.distinct < opts.min_distinct:
            c.reason = f"fewer than {opts.min_distinct} distinct values"
        elif opts.judge is None:
            c.reason = "needs a judge (--llm)"
        else:
            ex = samples(conn, schema, c, tables=tables) if opts.send_samples else None
            c.verdict = opts.judge.judge(c, tables[c.child], tables[c.parent], ex)
            if c.verdict.related and c.verdict.confidence >= opts.min_confidence:
                c.accepted = True
            else:
                # model text stays in the evidence only, not in logs
                c.reason = (f"judge: {c.verdict.reason}" if c.verdict.failed
                            else f"judge: not related (confidence {c.verdict.confidence:.2f})")

    # one target per column: keep the best accepted candidate
    best: dict[tuple[str, tuple[str, ...]], Candidate] = {}
    rank = {"name_rule": 2, "llm_proposed": 2, "vector": 1.5, "value_only": 1}

    def strength(c: Candidate) -> tuple[float, float, float]:
        conf = c.verdict.confidence if c.verdict else c.vec.similarity if c.method == "vector" else 1.0
        return rank[c.method], conf, c.inclusion

    for c in cands:
        if not c.accepted:
            continue
        k = (c.child, tuple(c.columns))
        cur = best.get(k)
        if cur is None or strength(c) > strength(cur):
            if cur:
                cur.accepted, cur.reason = False, f"another target fits better ({c.parent})"
            best[k] = c
        else:
            c.accepted, c.reason = False, f"another target fits better ({cur.parent})"
    opts.candidates = cands
    return cands


def _copies_own_key(conn: psycopg.Connection, schema: str, tables: dict[str, Table], c: Candidate) -> str:
    """Why a self-reference is a copy of its row's key rather than a reference; empty when it is not."""
    share = same_row_share(conn, schema, tables, c.child, c.column, c.parent_key)
    if share is None:
        return f"could not compare {c.column} with {c.parent_key} row by row"
    if share >= SAME_ROW_MAX:
        return f"equals its own row's {c.parent_key} in {share:.0%} of rows: a copy of the key, not a reference"
    return ""


def add_to_spec(spec: Spec, tables: dict[str, Table], cands: list[Candidate],
                warnings: list[str] | None = None) -> list[str]:
    """Add accepted candidates as edge labels. Returns the new label names.

    A child that is not a vertex (no primary key) becomes one edge between the two
    tables it references, when it references exactly two; otherwise it is reported
    in warnings and left out.
    """
    by_table = {l.table: l for l in spec.vertices()}  # label tables and table keys take the same form
    added: list[str] = []
    junction: dict[str, list[Candidate]] = {}
    for c in cands:
        if c.accepted and c.child not in by_table:
            junction.setdefault(c.child, []).append(c)
    drafted = {l.table for l in spec.edges()}
    for table, inferred in junction.items():
        t = tables.get(table)
        if t is None:
            continue
        if table in drafted:  # already an edge from its two declared foreign keys
            if warnings is not None:
                warnings.append(f"{table}: already an edge from its declared foreign keys; "
                                f"{len(inferred)} inferred reference(s) not added")
            continue
        # declared and inferred references together: (columns, parent label, parent columns, evidence)
        refs = []
        for fk in t.foreign_keys:
            v = by_table.get(fk.ref_table)
            if v is not None and set(fk.ref_columns) == set(v.key):
                cols = dict(zip(fk.ref_columns, fk.columns))
                refs.append(([cols[k] for k in v.key], v, list(v.key), None))
            else:
                refs.append((list(fk.columns), None, list(fk.ref_columns), None))
        for r in inferred:
            refs.append((list(r.columns), by_table.get(r.parent), list(r.parent_columns), r.evidence()))
        if len(refs) != 2 or any(v is None for _, v, _, _ in refs):
            if warnings is not None:
                warnings.append(f"{table}: no primary key and {len(refs)} reference(s) to vertices; "
                                "only a table that references exactly two becomes an edge, skipped")
            continue
        (ca, a, pa, ea), (cb, b, pb, eb) = refs
        if pa != list(a.key) or pb != list(b.key):
            if warnings is not None:
                warnings.append(f"{table}: references a unique key, not a primary key; skipped")
            continue
        name = link_name(t.relname)
        while name in spec.labels:
            name += "_"
        spec.labels[name] = Label(
            name=name,
            kind="edge",
            table=table,
            readers=sorted(t.readers),
            properties=[c for c in t.columns if c not in set(ca) | set(cb)],
            from_label=a.name,
            to_label=b.name,
            from_columns=ca,
            to_columns=cb,
            inferred={"junction": True, "from": ea or {"method": "declared"}, "to": eb or {"method": "declared"}},
        )
        added.append(name)
        if warnings is not None:  # the draft skipped it for lacking a primary key; it is an edge now
            warnings[:] = [w for w in warnings if not w.startswith(f"{table}: no primary key")]
    for c in cands:
        if not c.accepted or c.child in junction:
            continue
        child, parent = by_table.get(c.child), by_table.get(c.parent)
        if not child or not parent:
            continue
        t = tables.get(c.child)
        name = edge_name(t.relname if t else c.child,
                         ForeignKey("inferred", list(c.columns), c.parent, list(c.parent_columns)))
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
            to_columns=list(c.columns),
            to_key=list(c.parent_columns) if list(c.parent_columns) != list(parent.key) else [],
            inferred=c.evidence(),
        )
        added.append(name)
    spec.validate()
    return added


def describe(table: Table) -> str:
    cols = []
    for col in table.columns:
        typ = table.column_types.get(col, ("?", ""))[0]
        pk = (" primary key" + (" (found in the data)" if table.key_evidence else "")) if col in table.primary_key else ""
        note = f" -- {table.comments[col]}" if col in table.comments else ""
        cols.append(f"  {col} {typ}{pk}{note}")
    uniq = [f"  unique ({', '.join(k)})" for k in table.unique_keys]
    return f"table {table.name}\n" + "\n".join(cols + uniq)
