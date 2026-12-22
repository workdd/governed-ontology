"""Read a source schema (PostgreSQL, or a MariaDB/MySQL database) and its grants, and draft a spec from it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import psycopg

from . import source
from .spec import Label, Spec


@dataclass
class ForeignKey:
    name: str
    columns: list[str]
    ref_table: str  # a key of the tables it was read with: see Table.name
    ref_columns: list[str]


@dataclass
class Table:
    # the table's key in a read: its name in the first (default) schema, `schema.name` in the others,
    # the same form a label's source.table takes
    name: str
    columns: list[str]
    primary_key: list[str]
    foreign_keys: list[ForeignKey] = field(default_factory=list)
    readers: list[str] = field(default_factory=list)
    column_only_readers: dict[str, list[str]] = field(default_factory=dict)  # role -> columns
    column_types: dict[str, tuple[str, str]] = field(default_factory=dict)  # column -> (type, category)
    comments: dict[str, str] = field(default_factory=dict)  # column -> comment
    unique_keys: list[list[str]] = field(default_factory=list)  # UNIQUE constraints and plain unique indexes
    schema: str = ""  # set when the table is not in the default schema; name is then `schema.relname`
    readers_known: bool = True  # False when the login could not read every grant (MariaDB without the mysql tables)
    # set by keys_from_data when the primary key was found in the rows, not declared: the evidence for it
    key_evidence: dict = field(default_factory=dict)
    data_key_columns: set[str] = field(default_factory=set)  # columns whose key (primary or unique) is from the data

    @property
    def relname(self) -> str:
        """The table's name in its schema."""
        return self.name[len(self.schema) + 1:] if self.schema else self.name

    def source(self, default_schema: str) -> tuple[str, str]:
        return (self.schema or default_schema), self.relname

    @property
    def keys(self) -> list[list[str]]:
        """Column sets that identify one row: the primary key first, then unique keys."""
        out = [list(self.primary_key)] if self.primary_key else []
        return out + [k for k in self.unique_keys if k != self.primary_key]


def read_tables(conn: psycopg.Connection, schema: str) -> dict[str, Table]:
    if source.is_mariadb(conn):
        from . import mariadb
        notes: list[str] = []
        tables = mariadb.read_tables(conn, schema, notes)
        for n in notes:
            if n not in conn.notes:
                conn.notes.append(n)
        return tables
    tables: dict[str, Table] = {}
    for (name,) in conn.execute(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = %s AND c.relkind IN ('r', 'p') ORDER BY c.relname",
        (schema,),
    ):
        tables[name] = Table(name=name, columns=[], primary_key=[])

    for table, col, typ, cat, comment in conn.execute(
        """
        SELECT c.relname, a.attname, format_type(a.atttypid, a.atttypmod), t.typcategory::text,
               col_description(c.oid, a.attnum)
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_type t ON t.oid = a.atttypid
        WHERE n.nspname = %s AND a.attnum > 0 AND NOT a.attisdropped
          AND has_column_privilege(c.oid, a.attnum, 'SELECT')
        ORDER BY c.relname, a.attnum
        """,
        (schema,),
    ):
        t = tables.get(table)
        if t:
            t.columns.append(col)
            t.column_types[col] = (typ, cat)
            if comment:
                t.comments[col] = comment

    cons = conn.execute(
        """
        SELECT con.conname, con.contype, c.relname,
               ARRAY(SELECT a.attname FROM unnest(con.conkey) WITH ORDINALITY k(n, i)
                     JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = k.n ORDER BY k.i),
               rc.relname, rn.nspname,
               ARRAY(SELECT a.attname FROM unnest(con.confkey) WITH ORDINALITY k(n, i)
                     JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = k.n ORDER BY k.i)
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        LEFT JOIN pg_class rc ON rc.oid = con.confrelid
        LEFT JOIN pg_namespace rn ON rn.oid = rc.relnamespace
        WHERE n.nspname = %s AND con.contype IN ('p', 'f')
        -- column order, not constraint names: a link table's first foreign key is its `from` end
        ORDER BY c.relname, con.conkey[1], con.conname
        """,
        (schema,),
    ).fetchall()
    for conname, contype, table, cols, ref_table, ref_schema, ref_cols in cons:
        if table not in tables:
            continue
        if contype == "p":
            tables[table].primary_key = list(cols)
        else:
            # a table in another schema keeps its schema, so it never matches a same-named table here
            ref = ref_table if ref_schema == schema else f"{ref_schema}.{ref_table}"
            tables[table].foreign_keys.append(ForeignKey(conname, list(cols), ref, list(ref_cols or [])))

    for table, cols in conn.execute(
        """
        SELECT c.relname,
               ARRAY(SELECT a.attname FROM unnest(i.indkey) WITH ORDINALITY k(n, o)
                     JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = k.n ORDER BY k.o)
        FROM pg_index i
        JOIN pg_class c ON c.oid = i.indrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = %s AND i.indisunique AND NOT i.indisprimary
          AND i.indpred IS NULL AND i.indexprs IS NULL AND 0 <> ALL (i.indkey)
        ORDER BY 1, 2
        """,
        (schema,),
    ):
        t = tables.get(table)
        if t and list(cols) not in t.unique_keys and all(c in t.columns for c in cols):
            t.unique_keys.append(list(cols))

    for table, role in conn.execute(
        """
        SELECT DISTINCT c.relname, r.rolname
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
             aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a
        JOIN pg_roles r ON r.oid = a.grantee
        WHERE n.nspname = %s AND a.privilege_type = 'SELECT' AND a.grantee <> c.relowner
        ORDER BY 1, 2
        """,
        (schema,),
    ):
        if table in tables:
            tables[table].readers.append(role)

    for table, col, role in conn.execute(
        """
        SELECT c.relname, at.attname, r.rolname
        FROM pg_attribute at
        JOIN pg_class c ON c.oid = at.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace,
             aclexplode(at.attacl) a
        JOIN pg_roles r ON r.oid = a.grantee
        WHERE n.nspname = %s AND at.attacl IS NOT NULL AND a.privilege_type = 'SELECT'
        ORDER BY 1, 3, 2
        """,
        (schema,),
    ):
        t = tables.get(table)
        if t and role not in t.readers:
            t.column_only_readers.setdefault(role, []).append(col)
    return tables


def may_read(conn: psycopg.Connection, table: str) -> bool:
    """Whether the table exists and this login may select from it."""
    try:
        return conn.execute("SELECT to_regclass(%s) IS NOT NULL AND has_table_privilege(to_regclass(%s), 'SELECT')",
                            (table, table)).fetchone()[0]
    except psycopg.errors.InsufficientPrivilege:  # the schema is closed to this login
        return False


def readable_schemas(conn: psycopg.Connection, anything: bool = False) -> dict[str, int]:
    """Schemas with tables this login can read, and how many, most first.

    By default the ones to offer a person: whole tables, and no schema named as a graph is. With anything, every schema
    read_tables finds something in: also partitions alone, tables readable by column, and a graph's namesake.
    """
    if source.is_mariadb(conn):
        return dict(conn.execute(
            "SELECT TABLE_SCHEMA, COUNT(*) FROM information_schema.TABLES WHERE TABLE_TYPE = 'BASE TABLE' AND TABLE_SCHEMA "
            "NOT IN ('mysql', 'sys', 'information_schema', 'performance_schema') GROUP BY 1 ORDER BY 2 DESC, 1").fetchall())
    graphs: list[str] = []
    for table, column in (("governed_ontology.apply_log", "graph"), ("ag_catalog.ag_graph", "name")):
        if not anything and may_read(conn, table):
            graphs += [g for g, in conn.execute(f"SELECT DISTINCT {column}::text FROM {table}")]
    return dict(conn.execute(
        "SELECT n.nspname, count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE c.relkind IN ('r', 'p') AND (%s OR NOT c.relispartition) AND NOT starts_with(n.nspname, 'pg_') "
        "AND n.nspname <> ALL (%s) AND has_schema_privilege(n.oid, 'USAGE') "
        "AND (has_table_privilege(c.oid, 'SELECT') OR (%s AND has_any_column_privilege(c.oid, 'SELECT'))) "
        "GROUP BY 1 ORDER BY 2 DESC, 1", (
            anything, ["information_schema", "ag_catalog", "governed_ontology", *graphs], anything)).fetchall())


def read_schemas(conn: psycopg.Connection, schemas: list[str]) -> dict[str, Table]:
    """Tables of several schemas, keyed as a spec names them: plain in the first, `schema.table` in the others.

    Foreign keys between the schemas point at those keys too.
    """
    schemas = list(dict.fromkeys(schemas))
    out: dict[str, Table] = {}
    for s in schemas:
        for name, t in read_tables(conn, s).items():
            if s != schemas[0]:
                t.name, t.schema = f"{s}.{name}", s
            for fk in t.foreign_keys:
                rs, dot, rel = fk.ref_table.partition(".")
                if not dot:  # in the table's own schema
                    rs, rel = s, fk.ref_table
                fk.ref_table = rel if rs == schemas[0] else f"{rs}.{rel}"
            out[t.name] = t
    return out


# Key columns found in the data, not declared: only these types, and only values short enough to be identifiers.
_KEY_CATEGORIES = {"N", "S", "U"}
_NOT_KEY_TYPES = ("numeric", "real", "double precision", "json", "jsonb", "boolean", "bytea")
KEY_MAX_LENGTH = 128  # a longer value is text, not an identifier
KEY_MAX_ROWS = 1_000_000  # a larger keyless table is not scanned; declare its key instead
KEY_MIN_ROWS_UNIQUE = 3  # below this, every column of a table is distinct, so only the primary key is taken


def _identifier_rank(table: Table, col: str) -> int:
    """How much a column's name says "this row's identifier": 0 best. Names only order the choice; the data decides."""
    c, r = col.lower(), table.relname.lower()
    if c in ("id", "uuid"):
        return 0
    if c in (f"{r}_id", f"{r}id", f"{r}_uuid", f"{r}_key", f"{r}_no", f"{r}_code", f"{r}_cd"):
        return 1
    return 2


def keys_from_data(conn: psycopg.Connection, tables: dict[str, Table], schema: str,
                   max_rows: int = KEY_MAX_ROWS) -> list[str]:
    """Give a table that declares no key at all a primary key found in its rows. Returns notes for the user.

    Only a table with no primary key, no unique key and no foreign key is read (a table with two foreign keys is a
    link table and stays an edge). A column is a key candidate when, in every row, it has a value that is not NULL,
    not an empty or whitespace-only string, at most KEY_MAX_LENGTH characters, and different from every other
    row's (compared exactly, as graph keys are). The primary key is the candidate whose name says identifier
    (``id``, ``uuid``, ``<table>_id``, ...), else the first in column order; values with whitespace go last. The other
    candidates become unique keys when the table has at least KEY_MIN_ROWS_UNIQUE rows, so naming patterns can
    point at them.

    Such a key is weaker evidence than a declared one: it holds for the rows read now, and nothing stops a later
    row from repeating it (``load`` then fails on the duplicate). The table records why in ``key_evidence``, and the
    drafted vertex label carries it as ``inferred``.
    """
    maria = source.is_mariadb(conn)

    def q(name: str) -> str:
        return source.qi(conn, name)
    notes: list[str] = []
    for t in tables.values():
        if t.primary_key or t.unique_keys or t.foreign_keys:
            continue
        cols = [c for c in t.columns if t.column_types.get(c, ("", ""))[1] in _KEY_CATEGORIES
                and not t.column_types[c][0].startswith(_NOT_KEY_TYPES)]
        if not cols:
            continue
        s, rel = t.source(schema)
        frm = f"{q(s)}.{q(rel)}"
        parts = ["COUNT(*)"]
        for c in cols:
            text = t.column_types[c][1] == "S"
            v = q(c) if maria else (f"{q(c)}::text" if text else q(c))
            if maria:
                distinct = f"COUNT(DISTINCT BINARY {v})" if text else f"COUNT(DISTINCT {v})"
                blank = f"SUM(CASE WHEN {v} NOT REGEXP '[^[:space:]]' THEN 1 ELSE 0 END)" if text else "0"
                space = f"SUM(CASE WHEN {v} REGEXP '[[:space:]]' THEN 1 ELSE 0 END)" if text else "0"
                length = f"MAX(CHAR_LENGTH({v}))" if text else "0"
            else:
                distinct = f"COUNT(DISTINCT {v})"
                blank = f"count(*) FILTER (WHERE {v} !~ '[^[:space:]]')" if text else "0"
                space = f"count(*) FILTER (WHERE {v} ~ '[[:space:]]')" if text else "0"
                length = f"max(char_length({v}))" if text else "0"
            parts += [f"COUNT({q(c)})", distinct, blank, space, length]
        try:
            with conn.transaction():
                est = _estimated_rows(conn, s, rel)
                if est is not None and est > max_rows:
                    notes.append(f"{t.name}: no declared key and about {est} rows; not scanned for a key "
                                 f"(over {max_rows}), declare one")
                    continue
                row = conn.execute(f"SELECT {', '.join(parts)} FROM {frm}").fetchone()
        except source.errors() as e:
            notes.append(f"{t.name}: no declared key; could not read it for one ({type(e).__name__})")
            continue
        n = int(row[0] or 0)
        if n == 0:
            continue
        found = []  # (column, values with whitespace)
        for i, c in enumerate(cols):
            nonnull, distinct, blank, space, length = (int(x or 0) for x in row[1 + 5 * i: 6 + 5 * i])
            if nonnull == n and distinct == n and blank == 0 and length <= KEY_MAX_LENGTH:
                found.append((c, space))
        if not found:
            continue
        ranked = sorted(found, key=lambda x: (x[1] > 0, _identifier_rank(t, x[0]), t.columns.index(x[0])))
        pk = ranked[0][0]
        t.primary_key = [pk]
        t.data_key_columns = {pk}
        others = [c for c, _ in found if c != pk] if n >= KEY_MIN_ROWS_UNIQUE else []
        for c in others:
            t.unique_keys.append([c])
            t.data_key_columns.add(c)
        t.key_evidence = {
            "method": "data_key",
            "values_checked": n,
            "reason": f"no declared key; {pk} is distinct, not null and not blank in all {n} rows read",
        }
        if others:
            t.key_evidence["also_distinct"] = others
        notes.append(f"{t.name}: no declared key; key {pk} found in the data ({n} rows"
                     + (f"; unique in the data too: {', '.join(others)}" if others else "") + "), review it")
    return notes


def _estimated_rows(conn: psycopg.Connection, schema: str, table: str) -> int | None:
    """The catalog's row estimate, without counting."""
    if source.is_mariadb(conn):
        row = conn.execute("SELECT TABLE_ROWS FROM information_schema.TABLES WHERE TABLE_SCHEMA = %s "
                           "AND TABLE_NAME = %s", (schema, table)).fetchone()
    else:
        row = conn.execute("SELECT c.reltuples::bigint FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                           "WHERE n.nspname = %s AND c.relname = %s", (schema, table)).fetchone()
    return int(row[0]) if row and row[0] is not None and int(row[0]) >= 0 else None


def spec_tables(conn: psycopg.Connection, spec: Spec) -> dict[str, Table]:
    """The source tables of every schema the spec reads."""
    return read_schemas(conn, spec.schemas)


def label_name(table: str) -> str:
    return "".join(p[:1].upper() + p[1:] for p in re.split(r"[^A-Za-z0-9]+", table) if p) or table


def _drop_key_suffix(column: str, ref: str | None) -> str:
    """customer_uid -> customer when it references uid; customer_id -> customer."""
    for suffix in ([f"_{ref}"] if ref else []) + ["_id"]:
        if column.endswith(suffix) and len(column) > len(suffix):
            return column[: -len(suffix)]
    return column


def edge_name(table: str, fk: ForeignKey) -> str:
    refs = list(fk.ref_columns) + [None] * (len(fk.columns) - len(fk.ref_columns))
    target = "_".join(_drop_key_suffix(c, r) for c, r in zip(fk.columns, refs))
    return f"{table}_{target}".upper()


def link_name(table: str) -> str:
    """The edge name for a link table: its name upper-cased, separators kept (course_students -> COURSE_STUDENTS)."""
    return "_".join(p for p in re.split(r"[^A-Za-z0-9]+", table) if p).upper() or table.upper()


def _vertex_name(t: Table, taken: dict) -> str:
    """The label name of a table: from its own name, or with its schema in front when that is taken."""
    name = label_name(t.relname)
    if name in taken and t.schema:
        name = label_name(f"{t.schema}_{t.relname}")
    while name in taken:
        name += "_"
    return name


def draft_spec(tables: dict[str, Table], graph: str, schema: str,
               extra_schemas: list[str] | None = None) -> tuple[Spec, list[str]]:
    """Tables with a primary key become vertex labels, their foreign keys become edges.

    With extra_schemas, tables is a read_schemas() result: tables outside the first schema are read
    as `schema.table`, and their labels are named after the table alone unless another label has that name.
    """
    warnings: list[str] = []
    spec = Spec(graph=graph, version=1, schema=schema, extra_schemas=list(extra_schemas or []))
    by_table: dict[str, Label] = {}
    for t in tables.values():
        if not t.primary_key:
            continue  # a junction table at most: handled below, once every vertex exists
        label = Label(
            name=_vertex_name(t, spec.labels),
            kind="vertex",
            table=t.name,
            readers=sorted(t.readers),
            properties=list(t.columns),
            key=list(t.primary_key),
            inferred=dict(t.key_evidence) or None,
        )
        spec.labels[label.name] = label
        by_table[t.name] = label
        for role, cols in t.column_only_readers.items():
            warnings.append(
                f"{t.name}: role {role} can read only columns {cols}; column-level access is not mapped, "
                "split those columns into their own label if they must stay hidden"
            )

    for t in tables.values():
        child = by_table.get(t.name)
        if not child:
            continue
        for fk in t.foreign_keys:
            parent = by_table.get(fk.ref_table)
            if not parent:
                warnings.append(f"{t.name}.{fk.name}: target {fk.ref_table} is not a vertex, skipped")
                continue
            if set(fk.ref_columns) != set(parent.key):
                warnings.append(f"{t.name}.{fk.name}: does not reference the primary key of {fk.ref_table}, skipped")
                continue
            mapping = dict(zip(fk.ref_columns, fk.columns))
            name = edge_name(t.relname, fk)
            while name in spec.labels:
                name += "_"
            spec.labels[name] = Label(
                name=name,
                kind="edge",
                table=t.name,
                readers=sorted(t.readers),
                from_label=child.name,
                to_label=parent.name,
                from_columns=list(child.key),
                to_columns=[mapping[k] for k in parent.key],
            )
    # a table without a primary key that references exactly two vertices is a relation between them
    for t in tables.values():
        if t.primary_key:
            continue
        refs = [(fk, by_table.get(fk.ref_table)) for fk in t.foreign_keys]
        refs = [(fk, v) for fk, v in refs if v is not None and set(fk.ref_columns) == set(v.key)]
        if len(refs) != 2 or len(refs) != len(t.foreign_keys):
            warnings.append(f"{t.name}: no primary key, skipped"
                            + (" (an edge needs exactly two foreign keys to vertices)" if t.foreign_keys else ""))
            continue
        (fa, a), (fb, b) = refs
        name = link_name(t.relname)
        while name in spec.labels:
            name += "_"
        used = set(fa.columns) | set(fb.columns)
        spec.labels[name] = Label(
            name=name,
            kind="edge",
            table=t.name,
            readers=sorted(t.readers),
            properties=[c for c in t.columns if c not in used],
            from_label=a.name,
            to_label=b.name,
            from_columns=[dict(zip(fa.ref_columns, fa.columns))[k] for k in a.key],
            to_columns=[dict(zip(fb.ref_columns, fb.columns))[k] for k in b.key],
        )
    spec.validate()
    return spec, warnings


def source_schema_changes(spec: Spec, tables: dict[str, Table]) -> tuple[list[str], list[str]]:
    """(gone, new): what the spec reads that the source no longer has, and source tables and columns
    that no label reads and `exclude` does not name."""
    read: dict[str, set[str]] = {}
    gone: list[str] = []
    for l in spec.labels.values():
        cols = set(l.properties) | set(l.key) | set(l.from_columns) | set(l.to_columns)
        if l.valid_from:
            cols.add(l.valid_from)
        if l.row_acl and l.row_acl.column:
            cols.add(l.row_acl.column)
        read.setdefault(l.table, set()).update(cols)
        t = tables.get(l.table)
        if t is None:
            gone.append(f"{l.name} reads {spec.qualified(l.table)}, which is gone")
            continue
        gone.extend(f"{l.name} reads {spec.qualified(l.table)}.{c}, which is gone" for c in sorted(cols - set(t.columns)))
    excluded_tables, excluded_cols = set(), {}
    for e in spec.exclude:
        table, _, cols = e.partition(":")
        if cols:
            excluded_cols.setdefault(table, set()).update(c.strip() for c in cols.split(","))
        else:
            excluded_tables.add(table)
    new: list[str] = []
    for name, t in sorted(tables.items()):
        if name in excluded_tables:
            continue
        if name not in read:
            new.append(spec.qualified(name))
            continue
        skip = read[name] | excluded_cols.get(name, set())
        new.extend(f"{spec.qualified(name)}.{c}" for c in t.columns if c not in skip)
    return gone, new


def source_access_changes(spec: Spec, tables: dict[str, Table]) -> tuple[dict[str, list[str]], dict[str, list[str]]]:
    """(lost, gained): per label, readers that can no longer read its source table, and source readers that
    are not readers of the label. Labels whose source table is missing are left to load, which fails on them."""
    lost: dict[str, list[str]] = {}
    gained: dict[str, list[str]] = {}
    for l in spec.labels.values():
        t = tables.get(l.table)
        if t is None:
            continue
        src, spc = set(t.readers), set(l.readers)
        if spc - src and t.readers_known:  # never revoke on grants the login could not see
            lost[l.name] = sorted(spc - src)
        if src - spc:
            gained[l.name] = sorted(src - spc)
    return lost, gained


def readers_drift(spec: Spec, tables: dict[str, Table]) -> list[str]:
    """Where a label's readers differ from the source table's SELECT grants."""
    out: list[str] = []
    for l in spec.labels.values():
        t = tables.get(l.table)
        if t is None:
            out.append(f"{l.name}: source table {l.table} not found")
            continue
        src, spc = set(t.readers), set(l.readers)
        if spc - src and not t.readers_known:
            out.append(f"{l.name}: readers {sorted(spc - src)} not confirmed: the login cannot read every grant "
                       f"on {l.table}")
        elif spc - src:
            out.append(f"{l.name}: readers {sorted(spc - src)} cannot read source table {l.table}")
        if src - spc:
            out.append(f"{l.name}: source readers {sorted(src - spc)} of {l.table} are not readers of the label")
    return out
