"""Render the SQL that enforces a spec's read access on an Apache AGE graph.

Why each piece exists (verified on PG16 + AGE 1.6.0, see docs/design.md):

* RLS on a label table only covers ``MATCH (n:Label)``. ``MATCH (n)`` and edge
  traversal read the parent tables ``_ag_label_vertex`` / ``_ag_label_edge``
  through inheritance, where only the parent's policy applies. So the parents
  get a policy that re-checks the child's table privilege via ``tableoid``.
* An edge is visible only when both endpoints are visible, otherwise a hidden
  vertex's id leaks through ``start_id`` / ``end_id``.
* Variable-length paths (``age_vle``) and ``age_vertex_stats`` / ``age_graph_stats``
  read AGE's global graph cache, which ignores RLS. EXECUTE on them is revoked
  from PUBLIC and from every role that no graph's ``policy.vle_roles`` names
  (tracked per graph in ``governed_ontology.vle_grant``), so removing a role
  from ``vle_roles`` takes the privilege away again.
* A label table that the spec no longer lists is retired: every SELECT grant is
  revoked and its policy becomes ``USING (false)``. Its rows stay for the owner
  and for history, but no reader sees them.
* A row whose row ACL column is NULL gets ``_acl = ''``, which no role matches,
  unless the spec says ``if_missing: readers``.
* Helper functions pin ``search_path`` so a caller cannot shadow
  ``pg_has_role`` or other catalog functions from a schema of their own.
* The row condition is written into each policy rather than called through ``row_ok``:
  functions that pin ``search_path`` cannot be inlined, and calling them cost about
  170 µs a row against 2 µs written out. ``graphid_eq`` is marked LEAKPROOF so joins
  under the policy can use the id indexes (issue #34).
* Access decisions use role membership, never a session setting, because any
  user can change their own settings. The point-in-time setting
  ``governed_ontology.as_of`` is a view filter, not a security boundary.
"""

from __future__ import annotations

from .access_history import BLOCKED_THEN
from .dialect import AGE, DIALECTS, Dialect
from .spec import Spec
from .sqltext import qi, ql  # noqa: F401  (re-exported)

COMMON_HELPERS = r"""
CREATE SCHEMA IF NOT EXISTS governed_ontology;

-- transaction time: show the graph as it stood at this wall-clock instant (NULL: off)
CREATE OR REPLACE FUNCTION governed_ontology.known_at() RETURNS timestamptz
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT nullif(current_setting('governed_ontology.known_at', true), '')::timestamptz
$f$;

-- valid time; with known_at set and as_of not, the valid time is known_at as well
CREATE OR REPLACE FUNCTION governed_ontology.as_of() RETURNS timestamptz
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT coalesce(nullif(current_setting('governed_ontology.as_of', true), '')::timestamptz,
                  governed_ontology.known_at(), now())
$f$;

-- every role the current role belongs to; a policy calls it once per query, as an InitPlan
CREATE OR REPLACE FUNCTION governed_ontology.member_of() RETURNS text[]
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT coalesce(array_agg(rolname), '{}') FROM pg_roles WHERE pg_has_role(current_user, oid, 'MEMBER')
$f$;

GRANT USAGE ON SCHEMA governed_ontology TO PUBLIC;
GRANT EXECUTE ON FUNCTION governed_ontology.as_of(), governed_ontology.known_at(),
  governed_ontology.member_of() TO PUBLIC;
"""

AGE_HELPERS = r"""
CREATE OR REPLACE FUNCTION governed_ontology.prop(p ag_catalog.agtype, k text) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT nullif(ag_catalog.agtype_access_operator(
           VARIADIC ARRAY[p, to_json(k)::text::ag_catalog.agtype])::text, 'null')
$f$;

CREATE OR REPLACE FUNCTION governed_ontology.acl_ok(p ag_catalog.agtype) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT CASE
    WHEN governed_ontology.prop(p, '_acl') IS NULL THEN true
    ELSE EXISTS (SELECT 1 FROM pg_roles r
                 WHERE r.rolname = governed_ontology.prop(p, '_acl')
                   AND pg_has_role(current_user, r.oid, 'MEMBER'))
  END
$f$;

CREATE OR REPLACE FUNCTION governed_ontology.valid_at(p ag_catalog.agtype, t timestamptz) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT (governed_ontology.prop(p, '_valid_from') IS NULL OR governed_ontology.prop(p, '_valid_from')::timestamptz <= t)
     AND (governed_ontology.prop(p, '_valid_to')   IS NULL OR t < governed_ontology.prop(p, '_valid_to')::timestamptz)
$f$;

-- valid at t as the graph stood at wall-clock instant k: loaded by then, and a version
-- closed only after k still counts as open (closing writes _valid_to and _closed_at together)
CREATE OR REPLACE FUNCTION governed_ontology.known_valid_at(p ag_catalog.agtype, t timestamptz, k timestamptz)
RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT CASE WHEN k IS NULL THEN governed_ontology.valid_at(p, t) ELSE
       (governed_ontology.prop(p, '_loaded_at') IS NULL OR governed_ontology.prop(p, '_loaded_at')::timestamptz <= k)
   AND (governed_ontology.prop(p, '_valid_from') IS NULL OR governed_ontology.prop(p, '_valid_from')::timestamptz <= t)
   AND (governed_ontology.prop(p, '_valid_to') IS NULL OR t < governed_ontology.prop(p, '_valid_to')::timestamptz
        OR k < governed_ontology.prop(p, '_closed_at')::timestamptz)
  END
$f$;

CREATE OR REPLACE FUNCTION governed_ontology.row_ok(p ag_catalog.agtype) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT governed_ontology.acl_ok(p)
     AND (governed_ontology.prop(p, '_acl_now') IS NULL
          OR governed_ontology.prop(p, '_acl_now') = ANY (governed_ontology.member_of()))
     AND governed_ontology.known_valid_at(p, governed_ontology.as_of(), governed_ontology.known_at())
$f$;

-- graphid equality compares two integers: it cannot fail or reveal anything. Marked LEAKPROOF,
-- the planner may use it in index scans below the row policy; without it every join under RLS
-- scans whole tables (issue #34). Only a superuser may set it.
DO $l$ BEGIN
  IF (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) THEN
    ALTER FUNCTION ag_catalog.graphid_eq(ag_catalog.graphid, ag_catalog.graphid) LEAKPROOF;
  ELSIF NOT (SELECT proleakproof FROM pg_proc
             WHERE oid = 'ag_catalog.graphid_eq(ag_catalog.graphid, ag_catalog.graphid)'::regprocedure) THEN
    RAISE NOTICE 'governed_ontology: ask a superuser to run ALTER FUNCTION ag_catalog.graphid_eq(ag_catalog.graphid, ag_catalog.graphid) LEAKPROOF; without it, reader queries scan whole tables';
  END IF;
END $l$;

CREATE TABLE IF NOT EXISTS governed_ontology.vle_grant (
  graph text NOT NULL,
  role text NOT NULL,
  PRIMARY KEY (graph, role)
);
REVOKE ALL ON governed_ontology.vle_grant FROM PUBLIC;

GRANT USAGE ON SCHEMA governed_ontology TO PUBLIC;
-- only the policy helpers: a blanket grant on the schema would also reopen the governance
-- functions that return specs (governing, valid_votes), which governance.install revokes
GRANT EXECUTE ON FUNCTION governed_ontology.prop(ag_catalog.agtype, text), governed_ontology.as_of(),
  governed_ontology.acl_ok(ag_catalog.agtype), governed_ontology.valid_at(ag_catalog.agtype, timestamptz),
  governed_ontology.row_ok(ag_catalog.agtype), governed_ontology.known_at(),
  governed_ontology.known_valid_at(ag_catalog.agtype, timestamptz, timestamptz),
  governed_ontology.member_of() TO PUBLIC;
"""

# the AGE helpers on their own, kept under the old name
HELPERS = COMMON_HELPERS + AGE_HELPERS


def _prop(key: str, dialect: Dialect = AGE) -> str:
    return dialect.prop(key)


def time_check(dialect: Dialect = AGE) -> str:
    """The part of row_check about time: the version valid at as_of(), as known at known_at().

    On its own for a login that bypasses row-level security and would otherwise read every version at once.
    """
    vf, vt, la, cl = (dialect.prop(k) for k in ("_valid_from", "_valid_to", "_loaded_at", "_closed_at"))
    t, k = "(SELECT governed_ontology.as_of())", "(SELECT governed_ontology.known_at())"
    return (
        f"({vf} IS NULL OR {vf}::timestamptz <= {t})"
        # a version closed only after known_at still counts as open
        f" AND ({vt} IS NULL OR {t} < {vt}::timestamptz OR {k} < {cl}::timestamptz)"
        f" AND ({k} IS NULL OR {la} IS NULL OR {la}::timestamptz <= {k})"
    )


def row_check(dialect: Dialect = AGE, graph: str | None = None) -> str:
    """The row condition of row_ok, written out for a policy.

    With graph, also what a past instant needs besides today's grants: the role could read the label
    then (blocked_then, read once per query). In both, the row ACL holds for the version's own value
    and for the value the row has now (_acl_now, kept on past versions where the two differ).

    row_ok calls SQL functions that pin search_path, which the planner cannot inline, so each
    row paid about ten function calls (170 to 290 µs a row in CI, issue #34). Written into the policy,
    the names are resolved once when the policy is created, so a caller's search_path cannot
    change them, and the settings and role memberships are read once per query as InitPlans.
    """
    acl, acl_now = (dialect.prop(k) for k in ("_acl", "_acl_now"))
    then = (f" AND tableoid <> ALL ((SELECT governed_ontology.blocked_then({ql(graph)}, current_user))::oid[])"
            if graph is not None else "")
    member = "ANY ((SELECT governed_ontology.member_of())::text[])"
    return (f"({acl} IS NULL OR {acl} = {member}) AND ({acl_now} IS NULL OR {acl_now} = {member})"
            f" AND {time_check(dialect)}" + then)


def _ensure_role(role: str) -> str:
    return (
        f"DO $r$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = {ql(role)}) "
        f"THEN CREATE ROLE {qi(role)} NOLOGIN; END IF; END $r$;"
    )


def _revoke_all_grantees(schema: str, table: str) -> str:
    """Revoke SELECT from every current grantee except the owner, so removed readers lose access."""
    return f"""DO $r$ DECLARE g text; BEGIN
  FOR g IN SELECT DISTINCT grantee FROM information_schema.role_table_grants
           WHERE table_schema = {ql(schema)} AND table_name = {ql(table)}
             AND privilege_type = 'SELECT'
             AND grantee <> (SELECT pg_get_userbyid(c.relowner) FROM pg_class c
                             JOIN pg_namespace n ON n.oid = c.relnamespace
                             WHERE n.nspname = {ql(schema)} AND c.relname = {ql(table)})
  LOOP
    IF g = 'PUBLIC' THEN EXECUTE format('REVOKE SELECT ON %I.%I FROM PUBLIC', {ql(schema)}, {ql(table)});
    ELSE EXECUTE format('REVOKE SELECT ON %I.%I FROM %I', {ql(schema)}, {ql(table)}, g); END IF;
  END LOOP;
END $r$;"""


def _policy(schema: str, table: str, using: str) -> list[str]:
    t = f"{qi(schema)}.{qi(table)}"
    return [
        f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;",
        f"DROP POLICY IF EXISTS governed_ontology_read ON {t};",
        f"CREATE POLICY governed_ontology_read ON {t} FOR SELECT USING ({using});",
    ]


def render(spec: Spec, transaction: bool = True, dialect: Dialect | None = None) -> str:
    """The SQL that enforces spec on its graph. The store is dialect, else the spec's, else AGE."""
    d = dialect or (DIALECTS[spec.store] if spec.store else AGE)
    age = d.name == "age"
    g = spec.graph
    vparent = f"{qi(g)}.{qi(d.vparent)}"
    eparent = f"{qi(g)}.{qi(d.eparent)}"
    endpoints = (
        f"EXISTS (SELECT 1 FROM {vparent} v WHERE v.id {d.eq} start_id) "
        f"AND EXISTS (SELECT 1 FROM {vparent} v WHERE v.id {d.eq} end_id)"
    )
    readers = sorted({r for l in spec.labels.values() for r in l.readers} | set(spec.vle_roles))
    out: list[str] = [f"-- governed_ontology policy for graph {g}, ontology version {spec.version}"]
    if transaction:
        out.append("BEGIN;")
    out.append(COMMON_HELPERS)
    out.append(BLOCKED_THEN)
    if age:
        out.append(AGE_HELPERS)

    for role in sorted(spec.all_roles()):
        out.append(_ensure_role(role))

    if not age:
        # nobody but the owner creates tables in the graph's schema: a table that inherits a
        # parent would otherwise show its rows through the parent to every reader
        out.append(f"REVOKE CREATE ON SCHEMA {qi(g)} FROM PUBLIC;")
        out.append(f"REVOKE ALL ON {vparent}, {eparent} FROM PUBLIC;")
        out.append(f"REVOKE ALL ON SEQUENCE {qi(g)}._id_seq FROM PUBLIC;")
    for role in readers:
        if age:
            out.append(f"GRANT USAGE ON SCHEMA ag_catalog, {qi(g)} TO {qi(role)};")
            out.append(f"GRANT SELECT ON ag_catalog.ag_graph, ag_catalog.ag_label TO {qi(role)};")
        else:
            out.append(f"GRANT USAGE ON SCHEMA {qi(g)} TO {qi(role)};")
        out.append(f"GRANT SELECT ON {vparent}, {eparent} TO {qi(role)};")

    for label in spec.labels.values():
        out.append(f"-- {label.kind} {label.name}")
        out.append(_revoke_all_grantees(g, label.name))
        out.append(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON {qi(g)}.{qi(label.name)} FROM PUBLIC;")
        for role in label.readers:
            out.append(f"GRANT SELECT ON {qi(g)}.{qi(label.name)} TO {qi(role)};")
        using = row_check(d, g)
        if label.is_edge:
            using += f" AND {endpoints}"
        out += _policy(g, label.name, using)

    out.append("-- parent tables: re-check the child's privilege, catches MATCH (n) and ()-[e]->()")
    out += _policy(g, d.vparent, f"has_table_privilege(tableoid, 'SELECT') AND {row_check(d, g)}")
    out += _policy(
        g, d.eparent, f"has_table_privilege(tableoid, 'SELECT') AND {row_check(d, g)} AND {endpoints}"
    )

    out.append("-- labels of this graph that the spec no longer lists: retire them")
    listed = ", ".join(ql(n) for n in sorted(spec.labels))
    unlisted = f"AND lb.name NOT IN ({listed})" if listed else ""  # no labels: retire them all
    unlisted = unlisted.replace("lb.name", "x.name")
    out.append(f"""DO $r$ DECLARE l text; who text; BEGIN
  FOR l IN SELECT x.name FROM ({d.labels_sql(g)}) x WHERE true {unlisted}
  LOOP
    FOR who IN SELECT DISTINCT grantee FROM information_schema.role_table_grants
             WHERE table_schema = {ql(g)} AND table_name = l AND privilege_type = 'SELECT'
               AND grantee <> (SELECT pg_get_userbyid(c.relowner) FROM pg_class c
                               JOIN pg_namespace n ON n.oid = c.relnamespace
                               WHERE n.nspname = {ql(g)} AND c.relname = l)
    LOOP
      IF who = 'PUBLIC' THEN EXECUTE format('REVOKE SELECT ON %I.%I FROM PUBLIC', {ql(g)}, l);
      ELSE EXECUTE format('REVOKE SELECT ON %I.%I FROM %I', {ql(g)}, l, who); END IF;
    END LOOP;
    EXECUTE format('ALTER TABLE %I.%I ENABLE ROW LEVEL SECURITY', {ql(g)}, l);
    EXECUTE format('DROP POLICY IF EXISTS governed_ontology_read ON %I.%I', {ql(g)}, l);
    EXECUTE format('CREATE POLICY governed_ontology_read ON %I.%I FOR SELECT USING (false)', {ql(g)}, l);
  END LOOP;
END $r$;""")

    if age:
        out.append(
            "-- variable-length paths and graph stats read the global graph cache, which ignores RLS:\n"
            "-- only roles some graph trusts may run them (database-wide); everyone else loses EXECUTE"
        )
        roles_sql = ", ".join(f"({ql(g)}, {ql(r)})" for r in sorted(set(spec.vle_roles)))
        out.append(f"DELETE FROM governed_ontology.vle_grant WHERE graph = {ql(g)};")
        # other graphs keep their trust: register what their applied specs say before revoking
        # anything (the registry starts empty on upgrade), and forget graphs that no longer exist
        out.append(f"""DO $r$ BEGIN
      IF to_regclass('governed_ontology.apply_log') IS NOT NULL THEN
        INSERT INTO governed_ontology.vle_grant (graph, role)
        SELECT v.graph, r FROM governed_ontology.ontology_version v
        JOIN (SELECT graph, max(version) AS version FROM governed_ontology.apply_log GROUP BY graph) a USING (graph, version)
        CROSS JOIN LATERAL jsonb_array_elements_text(coalesce(v.spec->'policy'->'vle_roles', '[]')) r
        WHERE v.graph <> {ql(g)}
        ON CONFLICT DO NOTHING;
      END IF;
      DELETE FROM governed_ontology.vle_grant
      WHERE graph <> {ql(g)} AND graph NOT IN (SELECT name FROM ag_catalog.ag_graph);
    END $r$;""")
        if roles_sql:
            out.append(f"INSERT INTO governed_ontology.vle_grant (graph, role) VALUES {roles_sql};")
        out.append(
            """DO $r$ DECLARE f regprocedure; o oid; who text; BEGIN
      FOR f, o IN SELECT p.oid::regprocedure, p.proowner FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                  WHERE n.nspname = 'ag_catalog' AND p.proname IN ('age_vle', 'age_vertex_stats', 'age_graph_stats')
      LOOP
        EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', f);
        FOR who IN SELECT r.rolname FROM pg_proc p, aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
                   JOIN pg_roles r ON r.oid = a.grantee
                   WHERE p.oid = f AND a.privilege_type = 'EXECUTE' AND a.grantee <> o
                     AND r.rolname NOT IN (SELECT role FROM governed_ontology.vle_grant)
        LOOP EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM %I', f, who); END LOOP;  -- PUBLIC was revoked above
        FOR who IN SELECT DISTINCT role FROM governed_ontology.vle_grant
        LOOP EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', f, who); END LOOP;
      END LOOP;
    END $r$;"""
        )
    if transaction:
        out.append("COMMIT;")
    return "\n".join(out) + "\n"
