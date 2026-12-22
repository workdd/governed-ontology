"""The instants of a graph that can be read again: its loads, its approvals, and the ones people tagged.

* A tag is a name for one instant. It pins it too: ``prune`` keeps every version valid then.
* The timeline lists loads, approved and applied versions, and tags in one list, newest first. A reader of
  at least one label sees it, without the names of people. It says which instants ``prune`` thinned.
* ``prune_log.lost`` holds the time ranges of the versions a prune deleted. An instant inside one can no
  longer be read whole, and the tools say so instead of answering with rows missing.

Tags are written by the login that owns the table (the one that loads) and by the graph's approvers.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

import psycopg

TAG_NAME = re.compile(r"^[^\W\d][\w.\-]{0,62}$")

TABLE = """
CREATE SCHEMA IF NOT EXISTS governed_ontology;
CREATE TABLE IF NOT EXISTS governed_ontology.instant_tag (
  graph text NOT NULL,
  name text NOT NULL,
  as_of timestamptz NOT NULL,
  note text,
  created_by text NOT NULL DEFAULT current_user,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (graph, name)
);
ALTER TABLE governed_ontology.instant_tag ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON governed_ontology.instant_tag FROM PUBLIC;
"""

# as runs.POLICY: once the governance functions exist
POLICY = """
CREATE POLICY instant_tag_approver ON governed_ontology.instant_tag
  USING (governed_ontology.may_approve(graph, 0, current_user))
  WITH CHECK (governed_ontology.may_approve(graph, 0, current_user) AND created_by = current_user);
GRANT SELECT, INSERT, DELETE ON governed_ontology.instant_tag TO PUBLIC;
"""

# SECURITY DEFINER: readers may read neither load_log nor the tags. Each checks that the session can act as
# who, and answers nothing to a role that reads no label of the graph. Tables a graph never needed
# (approvals, prune_log) may be missing. to_jsonb(p)->'lost': a prune_log from before 0.18 has no such column.
FUNCTIONS = r"""
CREATE OR REPLACE FUNCTION governed_ontology.reads_graph(g text, who name) RETURNS boolean
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $f$
DECLARE s jsonb;
BEGIN
  IF to_regclass('governed_ontology.load_log') IS NOT NULL
     AND has_table_privilege(who, 'governed_ontology.load_log', 'SELECT') THEN RETURN true; END IF;
  IF to_regclass('governed_ontology.apply_log') IS NOT NULL THEN
    IF governed_ontology.may_approve(g, 0, who) THEN RETURN true; END IF;
    SELECT v.spec INTO s FROM governed_ontology.ontology_version v
      WHERE v.graph = g AND v.version = (SELECT max(version) FROM governed_ontology.apply_log WHERE graph = g);
    IF s IS NOT NULL THEN
      RETURN EXISTS (SELECT 1 FROM jsonb_object_keys(s->'labels') l WHERE governed_ontology.reads_label(g, s, l, who));
    END IF;
  END IF;
  RETURN EXISTS (SELECT 1 FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid
                 JOIN pg_namespace n ON n.oid = c.relnamespace
                 WHERE n.nspname = g AND has_table_privilege(who, c.oid, 'SELECT'));
END $f$;
REVOKE ALL ON FUNCTION governed_ontology.reads_graph(text, name) FROM PUBLIC;

CREATE OR REPLACE FUNCTION governed_ontology.lost(g text) RETURNS tstzmultirange
LANGUAGE plpgsql STABLE SET search_path = pg_catalog, pg_temp AS $f$
BEGIN
  IF to_regclass('governed_ontology.prune_log') IS NULL THEN RETURN '{}'; END IF;
  RETURN (SELECT coalesce(range_agg(x.r), '{}') FROM governed_ontology.prune_log p,
            unnest(coalesce((to_jsonb(p)->>'lost')::tstzmultirange, tstzmultirange(tstzrange(NULL, p.before)))) x(r)
          WHERE p.graph = g AND p.counts <> '{}'::jsonb);
END $f$;
REVOKE ALL ON FUNCTION governed_ontology.lost(text) FROM PUBLIC;

-- Whether the session may ask on behalf of who: as the role it switched to, else as its login. On a server that logs in
-- once and switches to each caller's role, the login may act as every caller; the caller may not.
CREATE OR REPLACE FUNCTION governed_ontology.acts_for(who name) RETURNS boolean
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT pg_has_role(me, who, 'USAGE') OR pg_has_role(me, who, 'SET')
  FROM (SELECT coalesce(nullif(current_setting('role', true), 'none'), session_user)::name) x(me)
$f$;
CREATE OR REPLACE FUNCTION governed_ontology.timeline_for(g text, who name, since timestamptz, until timestamptz, lim int)
RETURNS jsonb LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
DECLARE gone tstzmultirange; events jsonb := '[]'; n bigint;
BEGIN
  IF NOT governed_ontology.acts_for(who) THEN
    RAISE EXCEPTION 'session cannot act as %', who;
  END IF;
  IF NOT governed_ontology.reads_graph(g, who) THEN RETURN NULL; END IF;
  gone := governed_ontology.lost(g);
  since := coalesce(since, '-infinity'); until := coalesce(until, 'infinity');
  IF to_regclass('governed_ontology.load_log') IS NOT NULL THEN
    events := events || (SELECT coalesce(jsonb_agg(x.e), '[]') FROM (
      SELECT jsonb_build_object('kind', 'load', 'as_of', as_of, 'loaded_at', loaded_at, 'version', ontology_version) AS e
      FROM governed_ontology.load_log WHERE graph = g AND as_of BETWEEN since AND until
      ORDER BY as_of DESC LIMIT lim + 1) x);
  END IF;
  IF to_regclass('governed_ontology.apply_log') IS NOT NULL THEN
    events := events || (SELECT coalesce(jsonb_agg(x.e), '[]') FROM (
      SELECT jsonb_build_object('kind', 'approved', 'as_of', certified_at, 'version', version) AS e
      FROM governed_ontology.ontology_version WHERE graph = g AND certified_at BETWEEN since AND until
      ORDER BY certified_at DESC LIMIT lim + 1) x);
    events := events || (SELECT coalesce(jsonb_agg(x.e), '[]') FROM (
      SELECT jsonb_build_object('kind', 'applied', 'as_of', applied_at, 'version', version) AS e
      FROM governed_ontology.apply_log WHERE graph = g AND applied_at BETWEEN since AND until
      ORDER BY applied_at DESC LIMIT lim + 1) x);
  END IF;
  n := jsonb_array_length(events);
  SELECT coalesce(jsonb_agg(x.e), '[]') INTO events FROM (
    SELECT e FROM jsonb_array_elements(events) e ORDER BY (e->>'as_of')::timestamptz DESC LIMIT lim) x;
  events := events || (SELECT coalesce(jsonb_agg(jsonb_build_object('kind', 'tag', 'as_of', as_of, 'name', name,
                                                                    'note', note)), '[]')
                       FROM governed_ontology.instant_tag WHERE graph = g AND as_of BETWEEN since AND until);
  RETURN jsonb_build_object('more', n > lim, 'events', (
    SELECT coalesce(jsonb_agg(e || jsonb_build_object('whole', NOT (gone @> (e->>'as_of')::timestamptz))
                              ORDER BY (e->>'as_of')::timestamptz DESC,
                                       array_position(ARRAY['tag', 'load', 'applied', 'approved'], e->>'kind'), e->>'name'), '[]')
    FROM jsonb_array_elements(events) e));
END $f$;
GRANT EXECUTE ON FUNCTION governed_ontology.timeline_for(text, name, timestamptz, timestamptz, int) TO PUBLIC;

-- NULL when the graph at t (as known at k) can be read whole, else the nearest loads before and after that can
CREATE OR REPLACE FUNCTION governed_ontology.thinned_for(g text, who name, t timestamptz, k timestamptz)
RETURNS timestamptz[] LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
DECLARE gone tstzmultirange; seen timestamptz;
BEGIN
  IF NOT governed_ontology.acts_for(who) THEN
    RAISE EXCEPTION 'session cannot act as %', who;
  END IF;
  gone := governed_ontology.lost(g);
  IF isempty(gone) OR to_regclass('governed_ontology.load_log') IS NULL
     OR NOT governed_ontology.reads_graph(g, who) THEN RETURN NULL; END IF;
  t := coalesce(t, k);
  IF k IS NOT NULL THEN  -- what k knew after its last load is that load's state
    SELECT max(as_of) INTO seen FROM governed_ontology.load_log WHERE graph = g AND loaded_at <= k;
    t := least(t, seen);
  END IF;
  IF NOT gone @> t THEN RETURN NULL; END IF;
  RETURN (SELECT ARRAY[max(as_of) FILTER (WHERE as_of < t), min(as_of) FILTER (WHERE as_of > t)]
          FROM governed_ontology.load_log WHERE graph = g AND NOT gone @> as_of);
END $f$;
GRANT EXECUTE ON FUNCTION governed_ontology.thinned_for(text, name, timestamptz, timestamptz) TO PUBLIC;

CREATE OR REPLACE FUNCTION governed_ontology.tag_for(g text, who name, tag text) RETURNS timestamptz
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
BEGIN
  IF NOT governed_ontology.acts_for(who) THEN
    RAISE EXCEPTION 'session cannot act as %', who;
  END IF;
  IF NOT governed_ontology.reads_graph(g, who) THEN RETURN NULL; END IF;
  RETURN (SELECT as_of FROM governed_ontology.instant_tag WHERE graph = g AND name = tag);
END $f$;
GRANT EXECUTE ON FUNCTION governed_ontology.tag_for(text, name, text) TO PUBLIC;
"""


class InstantError(ValueError):
    """An instant or tag that cannot be used, worded for the caller."""


def _exists(conn: psycopg.Connection, table: str) -> bool:
    return conn.execute("SELECT to_regclass(%s) IS NOT NULL", (f"governed_ontology.{table}",)).fetchone()[0]


def installed(conn: psycopg.Connection) -> bool:
    return conn.execute("SELECT to_regprocedure('governed_ontology.tag_for(text, name, text)') IS NOT NULL").fetchone()[0]


def ensure(conn: psycopg.Connection, create: bool = True, replace: bool = False) -> None:
    """Create the table and functions, and open the table to approvers once the governance functions exist.

    replace: write the functions again, as apply does after an upgrade.
    """
    with conn.transaction():
        missing = not _exists(conn, "instant_tag")
        if missing and not create:
            return
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.tables'))")
        if missing:
            conn.execute(TABLE)
        if replace or not installed(conn):
            conn.execute(FUNCTIONS)
        if conn.execute(
                "SELECT to_regprocedure('governed_ontology.may_approve(text, int, name)') IS NOT NULL AND NOT EXISTS ("
                "SELECT 1 FROM pg_policy WHERE polname = 'instant_tag_approver' "
                "AND polrelid = 'governed_ontology.instant_tag'::regclass)").fetchone()[0]:
            conn.execute(POLICY)


def tags(conn: psycopg.Connection, graph: str) -> list[dict[str, Any]]:
    """The graph's tags, oldest instant first, as the login that loads or an approver reads them."""
    if not _exists(conn, "instant_tag"):
        return []
    rows = conn.execute("SELECT name, as_of, note, created_by, created_at FROM governed_ontology.instant_tag "
                        "WHERE graph = %s ORDER BY as_of, name", (graph,)).fetchall()
    return [dict(zip(("name", "as_of", "note", "created_by", "created_at"), r)) for r in rows]


def pins(conn: psycopg.Connection, graph: str) -> list[datetime]:
    """The tagged instants. Raises when row-level security could hide one: prune must not miss a pin."""
    if not _exists(conn, "instant_tag"):
        return []
    if conn.execute("SELECT row_security_active('governed_ontology.instant_tag')").fetchone()[0]:
        raise InstantError("prune needs a login that sees every tag: the owner of governed_ontology.instant_tag")
    return sorted({t["as_of"] for t in tags(conn, graph)})


def _lock(conn: psycopg.Connection, graph: str) -> None:
    # the lock loads and prunes take: no prune deletes what is being pinned
    conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || %s))", (graph,))


def add_tag(conn: psycopg.Connection, graph: str, name: str, as_of: datetime | None = None,
            note: str | None = None) -> datetime:
    """Name an instant and pin it; the last load's when none is given. Returns the instant."""
    if not TAG_NAME.match(name):
        raise InstantError(f"{name!r} is not a tag name: start with a letter, then letters, digits, _ . and -, "
                           "at most 63 characters")
    try:
        with conn.transaction():
            conn.execute("SELECT %s::timestamptz", (name,))
    except psycopg.Error:
        pass
    else:  # now, today, epoch, infinity
        raise InstantError(f"{name!r} is a time to PostgreSQL, so it cannot name one")
    ensure(conn)
    with conn.transaction():
        _lock(conn, graph)
        first, last, now = conn.execute("SELECT min((e->>'as_of')::timestamptz), max((e->>'as_of')::timestamptz), now() "
                                        "FROM jsonb_array_elements(governed_ontology.timeline_for(%s, current_user, NULL, "
                                        "NULL, 2147483646)->'events') e WHERE e->>'kind' = 'load'", (graph,)).fetchone()
        if last is None:
            raise InstantError(f"{graph} has no load that this login may see")
        at = as_of or last
        if at > max(now, last):
            raise InstantError(f"{at.isoformat()} is in the future: later loads would change what it shows")
        if at < first:
            raise InstantError(f"{at.isoformat()} is before the first load of {graph}, {first.isoformat()}")
        near = thinned(conn, graph, at)
        if near is not None:
            raise InstantError(warning(at.isoformat(), near))
        try:
            with conn.transaction():
                conn.execute("INSERT INTO governed_ontology.instant_tag (graph, name, as_of, note) VALUES (%s, %s, %s, %s)",
                             (graph, name, at, note))
        except psycopg.errors.UniqueViolation:
            raise InstantError(f"{graph} already has a tag {name}: delete it first to move it") from None
    return at


def drop_tag(conn: psycopg.Connection, graph: str, name: str) -> datetime:
    """Delete a tag. The versions it pinned stay until the next prune."""
    row = conn.execute("DELETE FROM governed_ontology.instant_tag WHERE graph = %s AND name = %s RETURNING as_of",
                       (graph, name)).fetchone() if _exists(conn, "instant_tag") else None
    if row is None:
        raise InstantError(f"{graph} has no tag {name} that this login may delete")
    return row[0]


def resolve(conn: psycopg.Connection, graph: str, value: str | None, role: str | None = None) -> str | None:
    """value when it is an ISO date or timestamp, else the instant of the tag of that name, for role or the current one."""
    if value is None:
        return None
    try:
        datetime.fromisoformat(value)
        return value
    except ValueError:
        pass
    if TAG_NAME.match(value) and installed(conn):
        at = conn.execute("SELECT governed_ontology.tag_for(%s, coalesce(%s::name, current_user), %s)",
                          (graph, role, value)).fetchone()[0]
        if at is not None:
            return at.isoformat()
    raise InstantError("as_of must be an ISO 8601 date or timestamp, or the name of a tag of this graph")


def at(conn: psycopg.Connection, graph: str, value: str | None, role: str | None = None) -> datetime | None:
    """resolve, as a datetime; a time without a zone is UTC."""
    if value is None:
        return None
    t = datetime.fromisoformat(resolve(conn, graph, value, role))
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def thinned(conn: psycopg.Connection, graph: str, as_of: datetime | str | None,
            known_at: datetime | str | None = None, role: str | None = None) -> list[datetime | None] | None:
    """None when the instant can be read whole, else the nearest load before and after it that can."""
    if (as_of is None and known_at is None) or not installed(conn):
        return None
    return conn.execute("SELECT governed_ontology.thinned_for(%s, coalesce(%s::name, current_user), %s::timestamptz, "
                        "%s::timestamptz)", (graph, role, as_of, known_at)).fetchone()[0]


def warning(when: str, near: list[datetime | None]) -> str:
    whole = " and ".join(t.isoformat() for t in near if t)
    return (f"prune deleted versions that were valid at {when}, so rows are missing there. "
            + (f"The nearest loads that can be read whole: {whole}." if whole else "No load can be read whole."))


def timeline(conn: psycopg.Connection, graph: str, since: datetime | None = None, until: datetime | None = None,
             limit: int = 100, role: str | None = None) -> dict[str, Any]:
    """Loads, approved and applied versions, and tags, newest first; every tag, and limit of the others."""
    if not installed(conn):
        raise InstantError(f"the timeline is not set up yet: run apply --graph {graph} --reapply")
    out = conn.execute("SELECT governed_ontology.timeline_for(%s, coalesce(%s::name, current_user), %s, %s, %s)",
                       (graph, role, since, until, max(1, min(int(limit), 10_000)))).fetchone()[0]
    if out is None:
        raise InstantError(f"{role or 'this login'} reads no label of {graph}")
    return {"graph": graph, **out}


def describe(e: dict[str, Any]) -> str:
    """One event of the timeline in words."""
    if e["kind"] == "tag":
        return e["name"] + (f": {e['note']}" if e.get("note") else "")
    version = f"v{e['version']}" if e.get("version") is not None else "a spec file"
    return {"load": f"loaded under {version}", "approved": f"{version} approved", "applied": f"{version} applied"}[e["kind"]]
