-- SQL Server graph tables under row-level security: what a reader can still learn.
-- Synthetic data only. Run as sysadmin on a scratch instance (it creates and drops go_probe):
--   sqlcmd -C -S localhost -U sa -P "$MSSQL_SA_PASSWORD" -i bench/sqlserver/probe.sql
-- See docs/sqlserver.md for the findings. Measured on SQL Server 2022 CU28 Developer (Linux container).
SET NOCOUNT ON;
SELECT @@VERSION AS version;
GO
IF DB_ID('go_probe') IS NOT NULL BEGIN ALTER DATABASE go_probe SET SINGLE_USER WITH ROLLBACK IMMEDIATE; DROP DATABASE go_probe; END
GO
CREATE DATABASE go_probe;
GO
USE go_probe;
GO
SET NOCOUNT ON;
GO
CREATE SCHEMA g;
GO
CREATE SCHEMA sec;
GO
-- The shape the age and postgres stores use: a row ACL column (_acl) on vertices, edges between them.
CREATE TABLE g.Customer (id int PRIMARY KEY, name nvarchar(100), _acl sysname NULL) AS NODE;
CREATE TABLE g.Product (id int PRIMARY KEY, name nvarchar(100)) AS NODE;
CREATE TABLE g.Bought (qty int, _from bigint NULL, _to bigint NULL) AS EDGE;
CREATE TABLE g.Knows (since int, _from bigint NULL, _to bigint NULL) AS EDGE;
GO
INSERT g.Customer VALUES (1, N'Ada', 'region_north'), (2, N'Brook', 'region_south'), (3, N'Cy', 'region_north'),
                         (4, N'Dee', 'region_south'), (5, N'Eve', NULL), (6, N'Fay', 'region_north');
INSERT g.Product VALUES (10, N'Widget'), (11, N'Gadget');
INSERT g.Bought ($from_id, $to_id, qty) SELECT c.$node_id, p.$node_id, 1 FROM g.Customer c, g.Product p
  WHERE (c.id = 1 AND p.id = 10) OR (c.id = 2 AND p.id IN (10, 11));
-- Ada -> Brook -> Cy -> Dee -> Fay, and Ada -> Eve -> Cy. Fay is north but reachable only through Dee (south).
INSERT g.Knows ($from_id, $to_id, since) SELECT a.$node_id, b.$node_id, 2020 + a.id FROM g.Customer a, g.Customer b
  WHERE (a.id = 1 AND b.id = 2) OR (a.id = 2 AND b.id = 3) OR (a.id = 3 AND b.id = 4) OR (a.id = 4 AND b.id = 6)
     OR (a.id = 1 AND b.id = 5) OR (a.id = 5 AND b.id = 3);
-- the loader would write these: a security predicate cannot read $from_id or $to_id (see below)
UPDATE g.Bought SET _from = GRAPH_ID_FROM_NODE_ID($from_id), _to = GRAPH_ID_FROM_NODE_ID($to_id);
UPDATE g.Knows SET _from = GRAPH_ID_FROM_NODE_ID($from_id), _to = GRAPH_ID_FROM_NODE_ID($to_id);
GO
CREATE ROLE region_north; CREATE ROLE region_south; CREATE ROLE customers_reader; CREATE ROLE products_reader;
CREATE USER sales_north WITHOUT LOGIN; CREATE USER sales_south WITHOUT LOGIN; CREATE USER nobody WITHOUT LOGIN;
ALTER ROLE region_north ADD MEMBER sales_north; ALTER ROLE region_south ADD MEMBER sales_south;
ALTER ROLE customers_reader ADD MEMBER sales_north; ALTER ROLE customers_reader ADD MEMBER sales_south;
ALTER ROLE products_reader ADD MEMBER sales_north; ALTER ROLE products_reader ADD MEMBER sales_south;
GRANT SELECT ON g.Customer TO customers_reader; GRANT SELECT ON g.Knows TO customers_reader;
GRANT SELECT ON g.Bought TO customers_reader; GRANT SELECT ON g.Product TO products_reader;
GO
PRINT '== 1. A security predicate cannot read edge endpoints';
GO
CREATE FUNCTION sec.acl_ok(@acl sysname) RETURNS TABLE WITH SCHEMABINDING AS
RETURN SELECT 1 AS ok WHERE @acl IS NULL OR IS_ROLEMEMBER(@acl) = 1;
GO
CREATE FUNCTION sec.any_ok(@a nvarchar(1000), @b nvarchar(1000)) RETURNS TABLE WITH SCHEMABINDING AS RETURN SELECT 1 AS ok;
GO
BEGIN TRY EXEC (N'CREATE SECURITY POLICY sec.p_try ADD FILTER PREDICATE sec.any_ok($from_id, $to_id) ON g.Knows');
  PRINT 'bind $from_id: accepted' END TRY BEGIN CATCH PRINT 'bind $from_id: ' + ERROR_MESSAGE() END CATCH
DECLARE @c sysname = (SELECT name FROM sys.columns WHERE object_id = OBJECT_ID('g.Knows') AND name LIKE 'from[_]id[_]%');
BEGIN TRY EXEC (N'CREATE SECURITY POLICY sec.p_try ADD FILTER PREDICATE sec.any_ok(' + @c + N', ' + @c + N') ON g.Knows');
  PRINT 'bind internal from_id: accepted' END TRY BEGIN CATCH PRINT 'bind internal from_id: ' + ERROR_MESSAGE() END CATCH
BEGIN TRY EXEC (N'ALTER TABLE g.Knows ADD f AS JSON_VALUE($from_id, ''$.id'')');
  PRINT 'computed column on $from_id: accepted' END TRY BEGIN CATCH PRINT 'computed column on $from_id: ' + ERROR_MESSAGE() END CATCH
GO
PRINT '== 2. Temporal tables';
BEGIN TRY EXEC (N'CREATE TABLE g.T (id int PRIMARY KEY, vf datetime2 GENERATED ALWAYS AS ROW START, vt datetime2 GENERATED ALWAYS AS ROW END, PERIOD FOR SYSTEM_TIME (vf, vt)) AS NODE WITH (SYSTEM_VERSIONING = ON)');
  PRINT 'temporal node table: accepted' END TRY BEGIN CATCH PRINT 'temporal node table: ' + ERROR_MESSAGE() END CATCH
GO
-- Edge predicates, first naive (EXISTS on the node table, trusting its own policy), then inline.
CREATE FUNCTION sec.knows_naive(@f bigint, @t bigint) RETURNS TABLE WITH SCHEMABINDING AS
RETURN SELECT 1 AS ok WHERE EXISTS (SELECT 1 FROM g.Customer c WHERE GRAPH_ID_FROM_NODE_ID(c.$node_id) = @f)
                         AND EXISTS (SELECT 1 FROM g.Customer c WHERE GRAPH_ID_FROM_NODE_ID(c.$node_id) = @t);
GO
CREATE FUNCTION sec.knows_inline(@f bigint, @t bigint) RETURNS TABLE WITH SCHEMABINDING AS
RETURN SELECT 1 AS ok WHERE HAS_PERMS_BY_NAME('g.Customer', 'OBJECT', 'SELECT') = 1
  AND EXISTS (SELECT 1 FROM g.Customer c WHERE GRAPH_ID_FROM_NODE_ID(c.$node_id) = @f AND (c._acl IS NULL OR IS_ROLEMEMBER(c._acl) = 1))
  AND EXISTS (SELECT 1 FROM g.Customer c WHERE GRAPH_ID_FROM_NODE_ID(c.$node_id) = @t AND (c._acl IS NULL OR IS_ROLEMEMBER(c._acl) = 1));
GO
CREATE FUNCTION sec.bought_inline(@f bigint, @t bigint) RETURNS TABLE WITH SCHEMABINDING AS
RETURN SELECT 1 AS ok WHERE HAS_PERMS_BY_NAME('g.Customer', 'OBJECT', 'SELECT') = 1 AND HAS_PERMS_BY_NAME('g.Product', 'OBJECT', 'SELECT') = 1
  AND EXISTS (SELECT 1 FROM g.Customer c WHERE GRAPH_ID_FROM_NODE_ID(c.$node_id) = @f AND (c._acl IS NULL OR IS_ROLEMEMBER(c._acl) = 1))
  AND EXISTS (SELECT 1 FROM g.Product p WHERE GRAPH_ID_FROM_NODE_ID(p.$node_id) = @t);
GO
CREATE SECURITY POLICY sec.nodes ADD FILTER PREDICATE sec.acl_ok(_acl) ON g.Customer WITH (STATE = ON);
GO
-- One probe as sales_north (member of region_north): sees Ada, Cy, Eve, Fay; not Brook or Dee.
CREATE PROCEDURE sec.probe AS
BEGIN
  SET NOCOUNT ON;
  DECLARE @r nvarchar(max);
  EXECUTE AS USER = 'sales_north';
  SELECT @r = STRING_AGG(name, ',') WITHIN GROUP (ORDER BY id) FROM g.Customer; PRINT '  customers: ' + ISNULL(@r, '-');
  SELECT @r = STRING_AGG(CONCAT(ISNULL(a.name, 'NULL'), '->', ISNULL(b.name, 'NULL')), ',') FROM g.Customer a, g.Knows k, g.Customer b WHERE MATCH(a-(k)->b);
  PRINT '  MATCH (a)-(Knows)->(b): ' + ISNULL(@r, '-');
  SELECT @r = STRING_AGG(CONCAT(ISNULL(a.name, 'NULL'), '->', ISNULL(p.name, 'NULL')), ',') FROM g.Customer a, g.Bought k, g.Product p WHERE MATCH(a-(k)->p);
  PRINT '  MATCH (a)-(Bought)->(p): ' + ISNULL(@r, '-');
  SELECT @r = STRING_AGG(CONCAT(JSON_VALUE($from_id, '$.id'), '>', JSON_VALUE($to_id, '$.id')), ' ') FROM g.Knows; PRINT '  Knows rows ($from_id>$to_id): ' + ISNULL(@r, '-');
  BEGIN TRY
    EXEC (N'SELECT STRING_AGG(b.name, ''->'') WITHIN GROUP (GRAPH PATH) AS path FROM g.Customer AS a, g.Knows FOR PATH AS k, g.Customer FOR PATH AS b WHERE MATCH(SHORTEST_PATH(a(-(k)->b)+)) AND a.id = 1');
  END TRY BEGIN CATCH PRINT '  SHORTEST_PATH from Ada: ' + ERROR_MESSAGE() END CATCH
  REVERT;
END
GO
PRINT '== 3. Node policy only';
EXEC sec.probe;
GO
CREATE SECURITY POLICY sec.edges_naive ADD FILTER PREDICATE sec.knows_naive(_from, _to) ON g.Knows WITH (STATE = ON);
GO
PRINT '== 4. + edge predicate that queries the node table (its policy is not applied inside a predicate)';
EXEC sec.probe;
GO
DROP SECURITY POLICY sec.edges_naive;
GO
CREATE SECURITY POLICY sec.edges ADD FILTER PREDICATE sec.knows_inline(_from, _to) ON g.Knows,
  ADD FILTER PREDICATE sec.bought_inline(_from, _to) ON g.Bought WITH (STATE = ON);
GO
PRINT '== 5. + edge predicate that repeats the endpoint checks inline';
EXEC sec.probe;
GO
PRINT '== 6. Errors in a reader''s own WHERE clause (sales_north; Brook is hidden from it)';
EXECUTE AS USER = 'sales_north';
DECLARE @r nvarchar(max);
BEGIN TRY SELECT @r = count(*) FROM g.Customer WHERE 1 / (CASE WHEN name = N'Brook' THEN 0 ELSE 1 END) = 1; PRINT '  name = Brook, scan: no error' END TRY BEGIN CATCH PRINT '  name = Brook, scan: ' + ERROR_MESSAGE() END CATCH
BEGIN TRY SELECT @r = count(*) FROM g.Customer WHERE 1 / (CASE WHEN name = N'Zed' THEN 0 ELSE 1 END) = 1; PRINT '  name = Zed (no such row), scan: no error' END TRY BEGIN CATCH PRINT '  name = Zed, scan: ' + ERROR_MESSAGE() END CATCH
BEGIN TRY SELECT @r = count(*) FROM g.Customer WHERE id = 2 AND 1 / (CASE WHEN name LIKE N'B%' THEN 0 ELSE 1 END) = 1; PRINT '  id 2 starts with B, seek: no error' END TRY BEGIN CATCH PRINT '  id 2 starts with B, seek: ' + ERROR_MESSAGE() END CATCH
BEGIN TRY SELECT @r = count(*) FROM g.Customer WHERE id = 2 AND 1 / (CASE WHEN name LIKE N'C%' THEN 0 ELSE 1 END) = 1; PRINT '  id 2 starts with C, seek: no error' END TRY BEGIN CATCH PRINT '  id 2 starts with C, seek: ' + ERROR_MESSAGE() END CATCH
BEGIN TRY SELECT @r = count(*) FROM g.Customer WHERE CAST(CASE WHEN name = N'Brook' THEN 'x' ELSE '1' END AS int) = 1; PRINT '  conversion: no error' END TRY BEGIN CATCH PRINT '  conversion: ' + ERROR_MESSAGE() END CATCH
BEGIN TRY SELECT @r = count(*) FROM g.Customer a, g.Knows k, g.Customer b WHERE MATCH(a-(k)->b) AND 1 / (CASE WHEN b.name = N'Brook' THEN 0 ELSE 1 END) = 1; PRINT '  inside MATCH: no error' END TRY BEGIN CATCH PRINT '  inside MATCH: ' + ERROR_MESSAGE() END CATCH
BEGIN TRY SELECT @r = sum(1 / (CASE WHEN name = N'Brook' THEN 0 ELSE 1 END)) FROM g.Customer; PRINT '  in the select list: no error' END TRY BEGIN CATCH PRINT '  in the select list: ' + ERROR_MESSAGE() END CATCH
REVERT;
GO
PRINT '== 7. Where the reader''s condition runs (plan of the seek above)';
GO
SET SHOWPLAN_TEXT ON;
GO
SELECT count(*) FROM g.Customer WHERE id = 2 AND 1 / (CASE WHEN name LIKE N'B%' THEN 0 ELSE 1 END) = 1;
GO
SET SHOWPLAN_TEXT OFF;
GO
CREATE STATISTICS st_name ON g.Customer(name) WITH FULLSCAN;
GO
PRINT '== 8. Metadata a reader sees';
EXECUTE AS USER = 'sales_north';
DECLARE @r nvarchar(max);
SELECT @r = STRING_AGG(CAST(rows AS varchar), ',') FROM sys.partitions WHERE object_id = OBJECT_ID('g.Customer') AND index_id IN (0, 1); PRINT '  sys.partitions rows of Customer: ' + ISNULL(@r, '-');
SELECT @r = STRING_AGG(CAST(GRAPH_ID_FROM_NODE_ID($node_id) AS varchar), ',') FROM g.Customer; PRINT '  graph ids it sees: ' + ISNULL(@r, '-');
SELECT @r = STRING_AGG(name, ',') FROM sys.security_policies; PRINT '  security policies: ' + ISNULL(@r, '-');
SELECT @r = LEFT(OBJECT_DEFINITION(OBJECT_ID('sec.acl_ok')), 60); PRINT '  predicate text: ' + ISNULL(@r, '(hidden)');
SELECT @r = STRING_AGG(CAST(h.range_high_key AS nvarchar(100)), ',') FROM sys.stats s CROSS APPLY sys.dm_db_stats_histogram(s.object_id, s.stats_id) h
  WHERE s.object_id = OBJECT_ID('g.Customer') AND s.name = 'st_name'; PRINT '  histogram of name: ' + ISNULL(@r, '(none)');
PRINT '  DBCC SHOW_STATISTICS of name:';
DBCC SHOW_STATISTICS ('g.Customer', st_name) WITH HISTOGRAM, NO_INFOMSGS;
REVERT;
GO
PRINT '== 9. A user without a grant';
EXECUTE AS USER = 'nobody';
DECLARE @r nvarchar(max);
BEGIN TRY SELECT @r = count(*) FROM g.Customer a, g.Knows k, g.Customer b WHERE MATCH(a-(k)->b); PRINT '  MATCH: no error' END TRY BEGIN CATCH PRINT '  MATCH: ' + ERROR_MESSAGE() END CATCH
REVERT;
GO
PRINT '== 10. Policies apply to sysadmin too (sa sees only rows with no ACL)';
DECLARE @r nvarchar(max);
SELECT @r = STRING_AGG(name, ',') FROM g.Customer; PRINT '  sa: ' + ISNULL(@r, '-');
GO
USE master;
GO
ALTER DATABASE go_probe SET SINGLE_USER WITH ROLLBACK IMMEDIATE;
DROP DATABASE go_probe;
GO
