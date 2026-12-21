-- Run as a superuser after setup.sql. A hand-written, minimal version of the three things
-- governed-ontology's `apply` generates from a spec (the generated policies also carry row ACLs and valid time).
LOAD 'age';
SET search_path = ag_catalog, "$user", public;

-- Fix 1: the vertex parent re-checks the child's privilege through tableoid, and the child's row rule.
ALTER TABLE shop._ag_label_vertex ENABLE ROW LEVEL SECURITY;
CREATE POLICY parent_read ON shop._ag_label_vertex FOR SELECT USING (
  has_table_privilege(tableoid, 'SELECT')
  AND (tableoid <> 'shop."Customer"'::regclass
       OR ag_catalog.agtype_access_operator(properties, '"region"'::agtype) = '"north"'::agtype));

-- Fix 2: the edge parent does the same, and an edge is visible only when both endpoints are.
ALTER TABLE shop._ag_label_edge ENABLE ROW LEVEL SECURITY;
CREATE POLICY parent_read ON shop._ag_label_edge FOR SELECT USING (
  has_table_privilege(tableoid, 'SELECT')
  AND EXISTS (SELECT 1 FROM shop._ag_label_vertex v WHERE v.id = start_id)
  AND EXISTS (SELECT 1 FROM shop._ag_label_vertex v WHERE v.id = end_id));
DROP POLICY knows_all ON shop."KNOWS";
CREATE POLICY knows_ends ON shop."KNOWS" FOR SELECT USING (
  EXISTS (SELECT 1 FROM shop._ag_label_vertex v WHERE v.id = start_id)
  AND EXISTS (SELECT 1 FROM shop._ag_label_vertex v WHERE v.id = end_id));

-- Fix 3: the global graph cache ignores RLS on AGE 1.8.0 and earlier, so untrusted roles may not call it.
REVOKE EXECUTE ON FUNCTION ag_catalog.age_vle(agtype, agtype, agtype, agtype, agtype, agtype, agtype, agtype) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION ag_catalog.age_vle(agtype, agtype, agtype, agtype, agtype, agtype, agtype) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION ag_catalog.age_vertex_stats(agtype, agtype) FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION ag_catalog.age_graph_stats(agtype) FROM PUBLIC;
