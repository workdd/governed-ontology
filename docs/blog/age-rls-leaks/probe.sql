-- Run after setup.sql, in the same database. Each query runs as the reader role.
LOAD 'age';
SET search_path = ag_catalog, "$user", public;
SET ROLE reader;
\echo '--- 0. labeled match: RLS works'
SELECT * FROM cypher('shop', $$ MATCH (n:Customer) RETURN n.name $$) AS (name agtype);
\echo '--- 1. unlabeled match reads the parent table _ag_label_vertex'
SELECT * FROM cypher('shop', $$ MATCH (n) RETURN label(n), properties(n) $$) AS (label agtype, props agtype);
\echo '--- 2. untyped edge match reads the parent table _ag_label_edge'
SELECT * FROM cypher('shop', $$ MATCH ()-[e]->() RETURN type(e), start_id(e), end_id(e) $$) AS (type agtype, s agtype, e agtype);
\echo '--- 3. variable-length path reads the global graph cache'
SELECT * FROM cypher('shop', $$ MATCH (a:Customer)-[*1..2]->(m) RETURN a.name, m $$) AS (start agtype, reached agtype);
\echo '--- 3b. graph stats'
SELECT * FROM ag_catalog.age_graph_stats('"shop"'::agtype);
RESET ROLE;
