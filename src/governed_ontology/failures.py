"""Errors a person can act on, in one line: what the command line prints instead of a traceback."""

from __future__ import annotations

import re

import psycopg

from . import mariadb, runs
from .spec import SpecError

# libpq's words for a connection string it cannot read. Its message can quote the string, password and all.
_BAD_ADDRESS = re.compile(r'missing "=" after|invalid connection option|invalid URI|unterminated quoted string|'
                          r'invalid integer value|invalid port number|invalid percent-encoded token|unexpected character')
_PASSWORD = re.compile(r'password authentication failed for user "([^"]*)"|no password supplied')
_NO_HOST = re.compile(r"could not translate host name|failed to resolve host|Name or service not known|"
                      r"nodename nor servname|Temporary failure in name resolution|getaddrinfo")
_AGE = re.compile(r"\bag_catalog\b|\bag_graph\b|\bag_label\b|\bcreate_graph\b")
_WHERE = "--dsn or --source (ONTOLOGY_DSN, ONTOLOGY_SOURCE_DSN)"
AGE_NEEDS = ("Apache AGE is installed in this database, and making a graph in it takes a superuser: connect as one, or "
             "use a database without the AGE extension, where a login that can create a schema and a role is enough")


def _not_connected(text: str) -> str:
    if m := _PASSWORD.search(text):
        who = f" for user {m.group(1)}" if m.group(1) else ""
        return f"cannot connect: the database did not accept the password{who}. Check the user and password in {_WHERE}"
    if _NO_HOST.search(text):
        return f"cannot connect: the host name in the address does not resolve. Check the host in {_WHERE}"
    return f"cannot connect to the database: {text.rstrip('.')}. Check {_WHERE}"


def explain(e: BaseException) -> str | None:
    """One line that says what went wrong and what to do; None for an error that is not the user's to fix."""
    if isinstance(e, SpecError):
        return str(e)
    if isinstance(e, mariadb.errors()):
        code, text = (e.args[0] if e.args else None), runs.error_text(e)
        if code in (1044, 1045):  # no such login, or not for this database
            return f"cannot connect to the MariaDB or MySQL source: {text}. Check the user and password in --source"
        return f"cannot connect to the MariaDB or MySQL source: {text}. Check --source" if code in (2003, 2005, 1049) else None
    if not isinstance(e, psycopg.Error):
        return None
    if isinstance(e, psycopg.errors.InsufficientPrivilege):
        text = runs.error_text(e)
        if _AGE.search(text):
            return f"{text}: {AGE_NEEDS}"
        return f"the database refused: {text}. Connect as a login that has this right, or ask the owner to grant it"
    state = e.sqlstate or ""
    if state[:2] in ("08", "28", "3D") or (not state and isinstance(e, psycopg.OperationalError)):
        return _not_connected(runs.error_text(e))
    if not state and _BAD_ADDRESS.search(str(e)):
        return f"the database address cannot be read. Give postgresql://user:password@host:5432/database in {_WHERE}"
    return None
