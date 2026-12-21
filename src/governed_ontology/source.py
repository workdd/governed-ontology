"""The relational source: PostgreSQL through psycopg, or MariaDB/MySQL through PyMySQL.

Only reading the source goes through here; the graph and its metadata are always PostgreSQL or Neo4j.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg

from . import db, mariadb
from .sqltext import qi as pg_qi


def connect(dsn: str, connect_timeout: int | None = None) -> Any:
    """A source connection: mysql:// and mariadb:// DSNs open MariaDB, anything else PostgreSQL."""
    if mariadb.is_dsn(dsn):
        return mariadb.connect(dsn, connect_timeout)
    return db.connect(dsn, connect_timeout=connect_timeout)


def is_mariadb(conn: Any) -> bool:
    return isinstance(conn, mariadb.Connection)


def errors(conn: Any = None) -> tuple[type[BaseException], ...]:
    """Exceptions a failed source query raises."""
    return (psycopg.Error, *mariadb.errors())


def qi(conn: Any, name: str) -> str:
    return mariadb.qi(name) if is_mariadb(conn) else pg_qi(name)


def default_schema(dsn: str) -> str | None:
    """The database a MariaDB DSN names, which plays the part of a schema; None for PostgreSQL."""
    if not mariadb.is_dsn(dsn):
        return None
    return mariadb.parse_dsn(dsn).get("database")


@contextmanager
def snapshot(conn: Any) -> Iterator[None]:
    """Every read inside sees one read-only snapshot."""
    if is_mariadb(conn):
        with conn.snapshot():
            yield
        return
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield
