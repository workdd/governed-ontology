-- Run as a superuser on a fresh database with Apache AGE installed (checked on PG16 + AGE 1.6.0).
-- A graph with customers in two regions and one payment, and a reader role that should see only
-- northern customers and no payments. "Plain RLS": row-level security on each label table, nothing else.
CREATE EXTENSION IF NOT EXISTS age;
LOAD 'age';
SET search_path = ag_catalog, "$user", public;

SELECT create_graph('shop');
SELECT * FROM cypher('shop', $$
  CREATE (a:Customer {name: 'Ada',   region: 'north'}),
         (b:Customer {name: 'Brook', region: 'south'}),
         (p:Payment  {amount: 990, card: '4111-xxxx'}),
         (b)-[:PAID]->(p),
         (a)-[:KNOWS]->(b)
$$) AS (x agtype);

CREATE ROLE reader NOLOGIN;
GRANT USAGE ON SCHEMA ag_catalog, shop TO reader;
GRANT SELECT ON ag_catalog.ag_graph, ag_catalog.ag_label TO reader;
-- Unlabeled MATCH (n) and ()-[e]->() read the parent tables, so a reader needs SELECT on them to run those at all.
GRANT SELECT ON shop._ag_label_vertex, shop._ag_label_edge TO reader;
-- The reader may read Customer and the KNOWS edge, but not Payment or PAID.
GRANT SELECT ON shop."Customer", shop."KNOWS" TO reader;

-- Row-level security on every label table: northern customers only, no payments, no PAID edges.
ALTER TABLE shop."Customer" ENABLE ROW LEVEL SECURITY;
CREATE POLICY north_only ON shop."Customer" FOR SELECT
  USING (ag_catalog.agtype_access_operator(properties, '"region"'::agtype) = '"north"'::agtype);
ALTER TABLE shop."Payment" ENABLE ROW LEVEL SECURITY;  -- no policy: deny all
ALTER TABLE shop."PAID"    ENABLE ROW LEVEL SECURITY;  -- no policy: deny all
ALTER TABLE shop."KNOWS"   ENABLE ROW LEVEL SECURITY;
CREATE POLICY knows_all ON shop."KNOWS" FOR SELECT USING (true);
