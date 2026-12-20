"""Load BIRD dev SQLite databases into PostgreSQL without their foreign keys.

The declared foreign keys are the ground truth, so they are written to
``truth/<db>.json`` and left out of the PostgreSQL schema. Primary keys stay:
both tools may use them.

    python bench/bird_to_pg.py BIRD_DEV_DIR DSN_WITHOUT_DBNAME OUT_DIR [db ...]
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date
import sys
from pathlib import Path

import psycopg

TYPES = {"INTEGER": "bigint", "INT": "bigint", "REAL": "double precision", "FLOAT": "double precision",
         "NUMERIC": "numeric", "TEXT": "text", "DATE": "date", "DATETIME": "timestamp", "BLOB": "bytea"}


def qi(s: str) -> str:
    return '"' + s.replace('"', '""') + '"'


def pg_type(t: str) -> str:
    t = (t or "TEXT").upper().split("(")[0].strip()
    return TYPES.get(t, "text")


def norm(name: str) -> str:
    """BIRD names contain spaces, capitals and symbols; PostgreSQL gets lower snake case."""
    out = "".join(ch.lower() if ch.isalnum() else "_" for ch in name.strip()).strip("_")
    while "__" in out:
        out = out.replace("__", "_")
    return out or "col"


def truth(con: sqlite3.Connection, tables: list[str]) -> list[dict]:
    pk = {t: [r[1] for r in sorted(con.execute(f"PRAGMA table_info({qi(t)})"), key=lambda r: r[5]) if r[5]]
          for t in tables}
    lower = {t.lower(): t for t in tables}
    out = []
    for t in tables:
        groups: dict[int, list] = {}
        for _id, seq, parent, frm, to, *_ in con.execute(f"PRAGMA foreign_key_list({qi(t)})"):
            groups.setdefault(_id, []).append((seq, parent, frm, to))
        for rows in groups.values():
            rows.sort()
            parent = lower.get(rows[0][1].lower())
            if parent is None:
                continue  # references a table that does not exist
            to = [r[3] for r in rows]
            if any(x is None for x in to):
                to = pk[parent]  # REFERENCES parent: its primary key
            out.append({"child": norm(t), "columns": [norm(r[2]) for r in rows],
                        "parent": norm(parent), "parent_columns": [norm(x) for x in to]})
    return out


def load(sqlite_path: Path, dsn: str, db: str) -> list[dict]:
    con = sqlite3.connect(sqlite_path)
    con.text_factory = lambda b: b.decode("utf-8", "replace")
    tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
    with psycopg.connect(f"{dsn}/postgres", autocommit=True) as admin:
        admin.execute(f"DROP DATABASE IF EXISTS {qi(db)} WITH (FORCE)")
        admin.execute(f"CREATE DATABASE {qi(db)}")
    with psycopg.connect(f"{dsn}/{db}") as pg:
        for t in tables:
            info = list(con.execute(f"PRAGMA table_info({qi(t)})"))
            cols = [(norm(r[1]), pg_type(r[2])) for r in info]
            pks = [norm(r[1]) for r in sorted(info, key=lambda r: r[5]) if r[5]]
            # a declared key that the data breaks would stop the load: check it first
            if pks:
                raw = [r[1] for r in sorted(info, key=lambda r: r[5]) if r[5]]
                dup = con.execute(f"SELECT count(*) FROM (SELECT 1 FROM {qi(t)} GROUP BY {', '.join(map(qi, raw))} "
                                  f"HAVING count(*) > 1)").fetchone()[0]
                # the copy below turns "" into NULL, so an empty key counts as a null key
                nul = con.execute(f"SELECT count(*) FROM {qi(t)} WHERE " +
                                  " OR ".join(f"{qi(c)} IS NULL OR {qi(c)} = ''" for c in raw)).fetchone()[0]
                if dup or nul:
                    print(f"  {db}.{t}: primary key dropped ({dup} duplicate keys, {nul} null keys)")
                    pks = []
            body = ", ".join(f"{qi(c)} {typ}" for c, typ in cols)
            if pks:
                body += f", PRIMARY KEY ({', '.join(map(qi, pks))})"
            pg.execute(f"CREATE TABLE {qi(norm(t))} ({body})")
            names = [r[1] for r in info]
            with pg.cursor().copy(f"COPY {qi(norm(t))} ({', '.join(qi(c) for c, _ in cols)}) FROM STDIN") as cp:
                for row in con.execute(f"SELECT {', '.join(map(qi, names))} FROM {qi(t)}"):
                    cp.write_row([None if v == "" else _cast(v, typ) for v, (_, typ) in zip(row, cols)])
        pg.execute("ANALYZE")
    return truth(con, tables)


def _cast(v, typ):
    if v is None:
        return None
    if typ == "bigint":
        try:
            return int(v)
        except (TypeError, ValueError):
            try:
                f = float(v)
                return int(f) if f.is_integer() else None
            except (TypeError, ValueError):
                return None
    if typ in ("double precision", "numeric"):
        try:
            return float(v)
        except (TypeError, ValueError):
            return None
    if typ in ("date", "timestamp"):
        s = str(v).strip()
        m = re.match(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
        if m:  # SQLite keeps any text: "1960-0-0" looks like a date but is not one
            try:
                date(*map(int, m.groups()))
            except ValueError:
                return None
        return s if s[:4].isdigit() and len(s) >= 8 else None
    if typ == "bytea":
        return v if isinstance(v, bytes) else str(v).encode()
    return str(v).replace("\x00", "")


def main() -> None:
    bird, dsn, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
    names = sys.argv[4:] or sorted(p.name for p in bird.iterdir() if (p / f"{p.name}.sqlite").exists())
    (out / "truth").mkdir(parents=True, exist_ok=True)
    for name in names:
        rel = load(bird / name / f"{name}.sqlite", dsn, f"bird_{name}")
        (out / "truth" / f"{name}.json").write_text(json.dumps(rel, indent=1), encoding="utf-8")
        print(f"{name}: {len(rel)} declared foreign keys")


if __name__ == "__main__":
    main()
