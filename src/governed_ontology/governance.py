"""Ontology versions with propose / approve / certify, enforced inside PostgreSQL.

The rules live in triggers so they hold for any client, not just this CLI:

* the proposer and approver are ``current_user``; clients cannot write them
* a new version must be larger than every earlier version of the graph
* an approver must be a member of one of the spec's ``governance.approvers``
  roles and must not be the proposer
* a version becomes ``certified`` when it reaches ``min_approvals``
* only the newest certified version can be applied, and never twice
"""

from __future__ import annotations

import json

import psycopg

from .spec import Spec

SCHEMA = r"""
CREATE SCHEMA IF NOT EXISTS governed_ontology;

CREATE TABLE IF NOT EXISTS governed_ontology.ontology_version (
  graph text NOT NULL,
  version int NOT NULL,
  spec jsonb NOT NULL,
  status text NOT NULL DEFAULT 'review' CHECK (status IN ('review', 'certified', 'superseded')),
  proposed_by text NOT NULL DEFAULT current_user,
  proposed_at timestamptz NOT NULL DEFAULT now(),
  certified_at timestamptz,
  PRIMARY KEY (graph, version)
);

CREATE TABLE IF NOT EXISTS governed_ontology.ontology_approval (
  graph text NOT NULL,
  version int NOT NULL,
  approver text NOT NULL DEFAULT current_user,
  decided_at timestamptz NOT NULL DEFAULT now(),
  comment text,
  PRIMARY KEY (graph, version, approver),
  FOREIGN KEY (graph, version) REFERENCES governed_ontology.ontology_version (graph, version)
);

CREATE TABLE IF NOT EXISTS governed_ontology.apply_log (
  graph text NOT NULL,
  version int NOT NULL,
  applied_by text NOT NULL DEFAULT current_user,
  applied_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (graph, version)
);

"""

TRIGGERS = r"""
CREATE OR REPLACE FUNCTION governed_ontology.tg_version_insert() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $f$
BEGIN
  NEW.proposed_by := current_user;
  NEW.proposed_at := now();
  NEW.status := 'review';
  NEW.certified_at := NULL;
  IF NEW.spec->>'graph' IS DISTINCT FROM NEW.graph OR (NEW.spec->>'version')::int IS DISTINCT FROM NEW.version THEN
    RAISE EXCEPTION 'spec graph/version do not match the row';
  END IF;
  IF governed_ontology.max_version(NEW.graph) >= NEW.version THEN
    RAISE EXCEPTION 'version % of % is not newer than existing versions', NEW.version, NEW.graph;
  END IF;
  RETURN NEW;
END $f$;

CREATE OR REPLACE FUNCTION governed_ontology.max_version(g text) RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT coalesce(max(version), 0) FROM governed_ontology.ontology_version WHERE graph = g
$f$;

-- the policy in force: the certified version (there is at most one); NULL before the first certification
CREATE OR REPLACE FUNCTION governed_ontology.governing(g text) RETURNS TABLE (version int, spec jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT version, spec FROM governed_ontology.ontology_version
  WHERE graph = g AND status = 'certified' ORDER BY version DESC LIMIT 1
$f$;

CREATE OR REPLACE FUNCTION governed_ontology.governing_version(g text) RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT version FROM governed_ontology.governing(g)
$f$;

-- votes that count: approvers who belong, now, to an approver role of the given policy
CREATE OR REPLACE FUNCTION governed_ontology.valid_votes(g text, ver int, policy jsonb) RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT count(*)::int FROM governed_ontology.ontology_approval a
  JOIN pg_roles who ON who.rolname = a.approver
  WHERE a.graph = g AND a.version = ver
    AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(coalesce(policy->'governance'->'approvers', '[]')) x(role)
                JOIN pg_roles r ON r.rolname = x.role
                WHERE pg_has_role(who.oid, r.oid, 'MEMBER'))
$f$;

-- an approver role of the policy in force (or, before the first certification, of the
-- version itself) that the given role belongs to. Takes the role as an argument because
-- inside SECURITY DEFINER current_user is the owner; membership is public in pg_roles anyway.
CREATE OR REPLACE FUNCTION governed_ontology.may_approve(g text, ver int, who name) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT EXISTS (
    SELECT 1 FROM jsonb_array_elements_text(coalesce(
             coalesce((SELECT spec FROM governed_ontology.governing(g)),
                      (SELECT spec FROM governed_ontology.ontology_version WHERE graph = g AND version = ver))
             ->'governance'->'approvers', '[]')) a(role)
    JOIN pg_roles r ON r.rolname = a.role
    JOIN pg_roles w ON w.rolname = who
    WHERE pg_has_role(w.oid, r.oid, 'MEMBER'))
$f$;

CREATE OR REPLACE FUNCTION governed_ontology.tg_approval_check() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $f$
DECLARE v record; gov int;
BEGIN
  NEW.approver := current_user;
  NEW.decided_at := now();
  SELECT * INTO v FROM governed_ontology.version_state(NEW.graph, NEW.version);
  IF v.status IS NULL THEN
    RAISE EXCEPTION 'no version % of %', NEW.version, NEW.graph;
  END IF;
  IF v.status <> 'review' THEN
    RAISE EXCEPTION 'version % of % is %, not under review', NEW.version, NEW.graph, v.status;
  END IF;
  IF v.proposed_by = current_user THEN
    RAISE EXCEPTION 'the proposer cannot approve their own version';
  END IF;
  -- who may approve comes from the policy in force (the certified version), not from
  -- the proposal: a proposal cannot name its own approvers. Only before a graph's
  -- first certification is a version approved under its own policy.
  gov := governed_ontology.governing_version(NEW.graph);
  IF gov IS NOT NULL AND gov >= NEW.version THEN
    RAISE EXCEPTION 'version % of % is older than certified version %', NEW.version, NEW.graph, gov;
  END IF;
  IF NOT governed_ontology.may_approve(NEW.graph, NEW.version, current_user) THEN
    RAISE EXCEPTION 'role % is not an approver of %', current_user, NEW.graph;
  END IF;
  RETURN NEW;
END $f$;

-- status and proposer only: a spec is readable only through the table and its policy
DROP FUNCTION IF EXISTS governed_ontology.version_info(text, int);
CREATE OR REPLACE FUNCTION governed_ontology.version_state(g text, ver int)
RETURNS TABLE (status text, proposed_by text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT status, proposed_by FROM governed_ontology.ontology_version WHERE graph = g AND version = ver
$f$;

CREATE OR REPLACE FUNCTION governed_ontology.tg_approval_certify() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
DECLARE need int; have int; proposed jsonb; policy jsonb;
BEGIN
  SELECT spec INTO proposed FROM governed_ontology.ontology_version WHERE graph = NEW.graph AND version = NEW.version;
  SELECT g.spec INTO policy FROM governed_ontology.governing(NEW.graph) g;
  policy := coalesce(policy, proposed);
  -- the stricter of the policy in force and the proposed one
  need := greatest(coalesce((proposed->'governance'->>'min_approvals')::int, 1),
                   coalesce((policy->'governance'->>'min_approvals')::int, 1));
  -- count only votes the policy in force still accepts: a vote cast under an older
  -- policy by someone it no longer names does not count
  have := governed_ontology.valid_votes(NEW.graph, NEW.version, policy);
  IF have >= need THEN
    UPDATE governed_ontology.ontology_version SET status = 'superseded'
      WHERE graph = NEW.graph AND status = 'certified' AND version < NEW.version;
    UPDATE governed_ontology.ontology_version SET status = 'certified', certified_at = now()
      WHERE graph = NEW.graph AND version = NEW.version;
  END IF;
  RETURN NULL;
END $f$;

DROP TRIGGER IF EXISTS version_insert ON governed_ontology.ontology_version;
CREATE TRIGGER version_insert BEFORE INSERT ON governed_ontology.ontology_version
  FOR EACH ROW EXECUTE FUNCTION governed_ontology.tg_version_insert();
DROP TRIGGER IF EXISTS approval_check ON governed_ontology.ontology_approval;
CREATE TRIGGER approval_check BEFORE INSERT ON governed_ontology.ontology_approval
  FOR EACH ROW EXECUTE FUNCTION governed_ontology.tg_approval_check();
DROP TRIGGER IF EXISTS approval_certify ON governed_ontology.ontology_approval;
CREATE TRIGGER approval_certify AFTER INSERT ON governed_ontology.ontology_approval
  FOR EACH ROW EXECUTE FUNCTION governed_ontology.tg_approval_certify();

REVOKE ALL ON governed_ontology.ontology_version, governed_ontology.ontology_approval, governed_ontology.apply_log FROM PUBLIC;
GRANT USAGE ON SCHEMA governed_ontology TO PUBLIC;
GRANT SELECT, INSERT ON governed_ontology.ontology_version, governed_ontology.ontology_approval TO PUBLIC;
GRANT SELECT ON governed_ontology.apply_log TO PUBLIC;
-- these return specs; only the owner's SECURITY DEFINER functions call them
REVOKE EXECUTE ON FUNCTION governed_ontology.governing(text), governed_ontology.valid_votes(text, int, jsonb) FROM PUBLIC;

-- A stored spec can carry an LLM's reason that repeats a column comment or a sample
-- value, so a spec is readable only by its proposer and by approvers (the owner, who
-- applies, bypasses row security). Status, proposer and approvers stay countable
-- through versions() for those who can read the version.
-- whoever approved a version may still read it after the approvers change
CREATE OR REPLACE FUNCTION governed_ontology.has_voted(g text, ver int, who name) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT EXISTS (SELECT 1 FROM governed_ontology.ontology_approval
                 WHERE graph = g AND version = ver AND approver = who)
$f$;

ALTER TABLE governed_ontology.ontology_version ENABLE ROW LEVEL SECURITY;
ALTER TABLE governed_ontology.ontology_approval ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS version_insert ON governed_ontology.ontology_version;
CREATE POLICY version_insert ON governed_ontology.ontology_version FOR INSERT WITH CHECK (true);
DROP POLICY IF EXISTS version_read ON governed_ontology.ontology_version;
CREATE POLICY version_read ON governed_ontology.ontology_version FOR SELECT
  USING (proposed_by = current_user OR governed_ontology.may_approve(graph, version, current_user)
         OR governed_ontology.has_voted(graph, version, current_user));
DROP POLICY IF EXISTS approval_insert ON governed_ontology.ontology_approval;
CREATE POLICY approval_insert ON governed_ontology.ontology_approval FOR INSERT WITH CHECK (true);
DROP POLICY IF EXISTS approval_read ON governed_ontology.ontology_approval;
CREATE POLICY approval_read ON governed_ontology.ontology_approval FOR SELECT
  USING (EXISTS (SELECT 1 FROM governed_ontology.ontology_version v
                 WHERE v.graph = ontology_approval.graph AND v.version = ontology_approval.version));

-- whether who may read label l of graph g under spec s: its table's SELECT privilege in the
-- PostgreSQL stores; in the neo4j and memgraph stores, which have no label tables, a reader of l
-- whose privileges who uses, as apply writes them into the store
CREATE OR REPLACE FUNCTION governed_ontology.reads_label(g text, s jsonb, l text, who name) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT CASE
    WHEN s->>'store' IN ('neo4j', 'memgraph') THEN EXISTS (
      SELECT 1 FROM jsonb_array_elements_text(coalesce(s->'labels'->l->'readers', '[]'::jsonb)) r(name)
      JOIN pg_roles pr ON pr.rolname = r.name WHERE pg_has_role(who, pr.oid, 'USAGE'))
    WHEN to_regclass(format('%I.%I', g, l)) IS NULL THEN false
    ELSE has_table_privilege(who, to_regclass(format('%I.%I', g, l)), 'SELECT')
  END
$f$;

-- Whether the session may ask on behalf of who: as the role it switched to, else as its login. On a server that logs in
-- once and switches to each caller's role, the login may act as every caller; the caller may not.
CREATE OR REPLACE FUNCTION governed_ontology.acts_for(who name) RETURNS boolean
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT pg_has_role(me, who, 'USAGE') OR pg_has_role(me, who, 'SET')
  FROM (SELECT coalesce(nullif(current_setting('role', true), 'none'), session_user)::name) x(me)
$f$;

-- what a reader needs from the applied spec: the shape of the labels it may read,
-- without readers lists or inference evidence. Callable for a role the session can act as.
CREATE OR REPLACE FUNCTION governed_ontology.label_shapes_for(g text, who name) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
DECLARE s jsonb;
BEGIN
  -- the session must be able to use or become the role, not merely be a member:
  -- a membership granted WITH INHERIT FALSE, SET FALSE gives neither
  IF NOT governed_ontology.acts_for(who) THEN
    RAISE EXCEPTION 'session cannot act as %', who;
  END IF;
  SELECT v.spec INTO s FROM governed_ontology.ontology_version v
    WHERE v.graph = g AND v.version = (SELECT max(version) FROM governed_ontology.apply_log WHERE graph = g);
  IF s IS NULL THEN RETURN NULL; END IF;
  RETURN coalesce((
    SELECT jsonb_object_agg(e.key, e.value - 'inferred' - 'readers')
    FROM jsonb_each(s->'labels') e
    WHERE governed_ontology.reads_label(g, s, e.key, who)), '{}'::jsonb);
END $f$;
CREATE OR REPLACE FUNCTION governed_ontology.label_shapes(g text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT governed_ontology.label_shapes_for(g, current_user)
$f$;
-- terms of the applied version whose labels the role may all read: a term names and
-- describes its labels, so it is shown only where each of them is
CREATE OR REPLACE FUNCTION governed_ontology.terms_for(g text, who name) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
DECLARE s jsonb;
BEGIN
  IF NOT governed_ontology.acts_for(who) THEN
    RAISE EXCEPTION 'session cannot act as %', who;
  END IF;
  SELECT v.spec INTO s FROM governed_ontology.ontology_version v
    WHERE v.graph = g AND v.version = (SELECT max(version) FROM governed_ontology.apply_log WHERE graph = g);
  IF s IS NULL THEN RETURN NULL; END IF;
  RETURN coalesce((
    SELECT jsonb_object_agg(t.key, t.value)
    FROM jsonb_each(coalesce(s->'terms', '{}'::jsonb)) t
    WHERE jsonb_array_length(coalesce(t.value->'labels', '[]'::jsonb)) > 0
      AND NOT EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(t.value->'labels') l(name)
        WHERE NOT governed_ontology.reads_label(g, s, l.name, who))), '{}'::jsonb);
END $f$;
CREATE OR REPLACE FUNCTION governed_ontology.terms(g text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT governed_ontology.terms_for(g, current_user)
$f$;
-- rules and metrics of the applied version on labels who may read; each names one label
CREATE OR REPLACE FUNCTION governed_ontology.definitions_for(g text, who name) RETURNS jsonb
LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $f$
DECLARE s jsonb;
BEGIN
  IF NOT governed_ontology.acts_for(who) THEN
    RAISE EXCEPTION 'session cannot act as %', who;
  END IF;
  SELECT v.spec INTO s FROM governed_ontology.ontology_version v
    WHERE v.graph = g AND v.version = (SELECT max(version) FROM governed_ontology.apply_log WHERE graph = g);
  IF s IS NULL THEN RETURN NULL; END IF;
  RETURN jsonb_build_object(
    'rules', coalesce((SELECT jsonb_object_agg(d.key, d.value) FROM jsonb_each(coalesce(s->'rules', '{}'::jsonb)) d
      WHERE governed_ontology.reads_label(g, s, d.value->>'label', who)), '{}'::jsonb),
    -- a metric along edges needs every edge it follows and every label they reach;
    -- a derived metric needs every metric it is derived from
    'metrics', (WITH base AS (
      SELECT d.key, d.value FROM jsonb_each(coalesce(s->'metrics', '{}'::jsonb)) d
      WHERE NOT d.value ? 'derived' AND NOT EXISTS (
        SELECT 1 FROM (SELECT d.value->>'label' AS l
                       UNION ALL SELECT x FROM jsonb_array_elements_text(coalesce(d.value->'via', '[]'::jsonb)) v(e),
                         LATERAL (VALUES (v.e), (s->'labels'->v.e->'source'->>'from'),
                                         (s->'labels'->v.e->'source'->>'to')) y(x)) need
        WHERE CASE WHEN need.l IS NULL THEN true ELSE NOT governed_ontology.reads_label(g, s, need.l, who) END))
    SELECT coalesce(jsonb_object_agg(m.key, m.value), '{}'::jsonb) FROM (
      SELECT key, value FROM base
      UNION ALL
      SELECT d.key, d.value FROM jsonb_each(coalesce(s->'metrics', '{}'::jsonb)) d
      WHERE d.value ? 'derived' AND NOT EXISTS (
        SELECT 1 FROM jsonb_array_elements_text(coalesce(d.value->'derived'->'of', '[]'::jsonb)) i(k)
        WHERE i.k NOT IN (SELECT key FROM base))) m));
END $f$;
CREATE OR REPLACE FUNCTION governed_ontology.definitions(g text) RETURNS jsonb
LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp AS $f$
  SELECT governed_ontology.definitions_for(g, current_user)
$f$;
"""


class GovernanceError(RuntimeError):
    pass


def install(conn: psycopg.Connection) -> None:
    with conn.transaction():
        conn.execute(SCHEMA)
        conn.execute(TRIGGERS)
        from . import instants, runs
        runs.ensure(conn, create=False)  # loads that ran before this: their history opens to approvers
        instants.ensure(conn, create=False, replace=True)  # and the tags


def propose(conn: psycopg.Connection, spec: Spec) -> None:
    try:
        conn.execute(
            "INSERT INTO governed_ontology.ontology_version (graph, version, spec) VALUES (%s, %s, %s::jsonb)",
            (spec.graph, spec.version, json.dumps(spec.to_dict())),
        )
    except psycopg.errors.RaiseException as e:
        raise GovernanceError(e.diag.message_primary) from e


def approve(conn: psycopg.Connection, graph: str, version: int, comment: str | None = None) -> str:
    try:
        conn.execute(
            "INSERT INTO governed_ontology.ontology_approval (graph, version, comment) VALUES (%s, %s, %s)",
            (graph, version, comment),
        )
    except psycopg.errors.RaiseException as e:
        raise GovernanceError(e.diag.message_primary) from e
    except psycopg.errors.UniqueViolation as e:
        raise GovernanceError("already approved by this role") from e
    return status(conn, graph, version)


def status(conn: psycopg.Connection, graph: str, version: int) -> str:
    # through version_state: status is not secret, and the approver of a version that just
    # changed the approvers may no longer be one of them
    row = conn.execute("SELECT status FROM governed_ontology.version_state(%s, %s)", (graph, version)).fetchone()
    if not row:
        raise GovernanceError(f"no version {version} of {graph}")
    return row[0]


def versions(conn: psycopg.Connection, graph: str) -> list[dict]:
    rows = conn.execute(
        """SELECT v.version, v.status, v.proposed_by, v.proposed_at, v.certified_at,
                  coalesce(array_agg(a.approver ORDER BY a.decided_at) FILTER (WHERE a.approver IS NOT NULL), '{}'),
                  (SELECT applied_at FROM governed_ontology.apply_log l WHERE l.graph = v.graph AND l.version = v.version)
           FROM governed_ontology.ontology_version v
           LEFT JOIN governed_ontology.ontology_approval a USING (graph, version)
           WHERE v.graph = %s GROUP BY v.graph, v.version ORDER BY v.version""",
        (graph,),
    ).fetchall()
    keys = ("version", "status", "proposed_by", "proposed_at", "certified_at", "approvers", "applied_at")
    return [dict(zip(keys, r)) for r in rows]


def get_spec(conn: psycopg.Connection, graph: str, version: int) -> Spec:
    row = conn.execute(
        "SELECT spec FROM governed_ontology.ontology_version WHERE graph = %s AND version = %s", (graph, version)
    ).fetchone()
    if not row:
        raise GovernanceError(f"no version {version} of {graph} that this role may read")
    return Spec.from_dict(row[0])


def label_shapes(conn: psycopg.Connection, graph: str) -> dict[str, dict]:
    """Shapes of the applied labels the current role may read: what a reader may see of the spec."""
    try:
        row = conn.execute("SELECT governed_ontology.label_shapes(%s)", (graph,)).fetchone()
    except psycopg.errors.UndefinedFunction as e:
        raise GovernanceError("governance tables are not installed") from e
    return row[0] or {}


def terms(conn: psycopg.Connection, graph: str) -> dict[str, dict]:
    """Terms of the applied version whose labels the current role may all read."""
    try:
        row = conn.execute("SELECT governed_ontology.terms(%s)", (graph,)).fetchone()
    except psycopg.errors.UndefinedFunction as e:
        raise GovernanceError("governance tables are not installed, or are older than terms: "
                              "run `governed-ontology ontology install` again") from e
    return row[0] or {}


def definitions(conn: psycopg.Connection, graph: str) -> dict[str, dict]:
    """Rules and metrics of the applied version on labels the current role may read."""
    try:
        row = conn.execute("SELECT governed_ontology.definitions(%s)", (graph,)).fetchone()
    except psycopg.errors.UndefinedFunction as e:
        raise GovernanceError("governance tables are older than rules and metrics: "
                              "run `governed-ontology ontology install` again") from e
    return row[0] or {"rules": {}, "metrics": {}}


def readable_spec(conn: psycopg.Connection, graph: str) -> Spec:
    """The applied spec, or for a role that may not read it, the shapes of the labels it may read."""
    try:
        return applied_spec(conn, graph)
    except GovernanceError:
        v = applied_version(conn, graph)
        if v is None:
            raise
    from .spec import _label_from_dict
    spec = Spec(graph=graph, version=v, schema="")
    for name, d in label_shapes(conn, graph).items():
        spec.labels[name] = _label_from_dict(name, d)
    return spec


def lock(conn: psycopg.Connection, graph: str) -> None:
    """Serialize apply and load of one graph until the transaction ends."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('governed_ontology:' || %s, 0))", (graph,))


def certified_to_apply(conn: psycopg.Connection, graph: str) -> Spec:
    row = conn.execute(
        "SELECT version, spec FROM governed_ontology.ontology_version WHERE graph = %s AND status = 'certified'", (graph,)
    ).fetchone()
    if not row:
        raise GovernanceError(f"{graph} has no certified version")
    last = applied_version(conn, graph)
    if last is not None and row[0] <= last:
        raise GovernanceError(f"certified version {row[0]} of {graph} is already applied")
    return Spec.from_dict(row[1])


def applied_version(conn: psycopg.Connection, graph: str) -> int | None:
    return conn.execute("SELECT max(version) FROM governed_ontology.apply_log WHERE graph = %s", (graph,)).fetchone()[0]


def applied_spec(conn: psycopg.Connection, graph: str) -> Spec:
    v = applied_version(conn, graph)
    if v is None:
        raise GovernanceError(f"{graph} has no applied version; run `governed-ontology apply` first")
    return get_spec(conn, graph, v)


def record_apply(conn: psycopg.Connection, spec: Spec) -> None:
    conn.execute("INSERT INTO governed_ontology.apply_log (graph, version) VALUES (%s, %s)", (spec.graph, spec.version))
