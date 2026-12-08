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
  from PUBLIC and granted to ``policy.vle_roles`` only.
* Helper functions pin ``search_path`` so a caller cannot shadow
  ``pg_has_role`` or other catalog functions from a schema of their own.
* Access decisions use role membership, never a session setting, because any
  user can change their own settings. The point-in-time setting
  ``governed_ontology.as_of`` is a view filter, not a security boundary.
"""

from __future__ import annotations

from .spec import Spec

HELPERS = r"""
CREATE SCHEMA IF NOT EXISTS governed_ontology;

CREATE OR REPLACE FUNCTION governed_ontology.prop(p ag_catalog.agtype, k text) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT nullif(ag_catalog.agtype_access_operator(
           VARIADIC ARRAY[p, to_json(k)::text::ag_catalog.agtype])::text, 'null')
$f$;

CREATE OR REPLACE FUNCTION governed_ontology.as_of() RETURNS timestamptz
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT coalesce(nullif(current_setting('governed_ontology.as_of', true), '')::timestamptz, now())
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

CREATE OR REPLACE FUNCTION governed_ontology.row_ok(p ag_catalog.agtype) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $f$
  SELECT governed_ontology.acl_ok(p) AND governed_ontology.valid_at(p, governed_ontology.as_of())
$f$;

GRANT USAGE ON SCHEMA governed_ontology TO PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA governed_ontology TO PUBLIC;
"""


def qi(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def ql(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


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
  LOOP EXECUTE format('REVOKE SELECT ON %I.%I FROM %I', {ql(schema)}, {ql(table)}, g); END LOOP;
END $r$;"""


def _policy(schema: str, table: str, using: str) -> list[str]:
    t = f"{qi(schema)}.{qi(table)}"
    return [
        f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY;",
        f"DROP POLICY IF EXISTS governed_ontology_read ON {t};",
        f"CREATE POLICY governed_ontology_read ON {t} FOR SELECT USING ({using});",
    ]


def render(spec: Spec, transaction: bool = True) -> str:
    g = spec.graph
    vparent = f"{qi(g)}._ag_label_vertex"
    endpoints = (
        f"EXISTS (SELECT 1 FROM {vparent} v WHERE v.id OPERATOR(ag_catalog.=) start_id) "
        f"AND EXISTS (SELECT 1 FROM {vparent} v WHERE v.id OPERATOR(ag_catalog.=) end_id)"
    )
    readers = sorted({r for l in spec.labels.values() for r in l.readers} | set(spec.vle_roles))
    out: list[str] = [f"-- governed_ontology policy for graph {g}, ontology version {spec.version}"]
    if transaction:
        out.append("BEGIN;")
    out.append(HELPERS)

    for role in sorted(spec.all_roles()):
        out.append(_ensure_role(role))

    for role in readers:
        out.append(f"GRANT USAGE ON SCHEMA ag_catalog, {qi(g)} TO {qi(role)};")
        out.append(f"GRANT SELECT ON ag_catalog.ag_graph, ag_catalog.ag_label TO {qi(role)};")
        out.append(f"GRANT SELECT ON {vparent}, {qi(g)}._ag_label_edge TO {qi(role)};")

    for label in spec.labels.values():
        out.append(f"-- {label.kind} {label.name}")
        out.append(_revoke_all_grantees(g, label.name))
        out.append(f"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON {qi(g)}.{qi(label.name)} FROM PUBLIC;")
        for role in label.readers:
            out.append(f"GRANT SELECT ON {qi(g)}.{qi(label.name)} TO {qi(role)};")
        using = "governed_ontology.row_ok(properties)"
        if label.is_edge:
            using += f" AND {endpoints}"
        out += _policy(g, label.name, using)

    out.append("-- parent tables: re-check the child's privilege, catches MATCH (n) and ()-[e]->()")
    out += _policy(g, "_ag_label_vertex", "has_table_privilege(tableoid, 'SELECT') AND governed_ontology.row_ok(properties)")
    out += _policy(
        g, "_ag_label_edge", f"has_table_privilege(tableoid, 'SELECT') AND governed_ontology.row_ok(properties) AND {endpoints}"
    )

    out.append(
        "-- variable-length paths and graph stats read the global graph cache, which ignores RLS:\n"
        "-- only trusted roles may run them (database-wide)"
    )
    out.append(
        """DO $r$ DECLARE f regprocedure; BEGIN
  FOR f IN SELECT p.oid::regprocedure FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
           WHERE n.nspname = 'ag_catalog' AND p.proname IN ('age_vle', 'age_vertex_stats', 'age_graph_stats')
  LOOP EXECUTE format('REVOKE EXECUTE ON FUNCTION %s FROM PUBLIC', f);"""
        + "".join(f"\n    EXECUTE format('GRANT EXECUTE ON FUNCTION %s TO %I', f, {ql(r)});" for r in spec.vle_roles)
        + "\n  END LOOP;\nEND $r$;"
    )
    if transaction:
        out.append("COMMIT;")
    return "\n".join(out) + "\n"
