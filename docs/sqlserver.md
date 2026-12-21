# SQL Server graph tables with row-level security

Can a SQL Server database hold a governed-ontology graph, with node and edge tables for the graph and row-level security for access, the way AGE does on PostgreSQL? This page answers [issue #60](https://github.com/workdd/governed-ontology/issues/60). Back to [access control](security.md).

## Conclusion

**No SQL Server store.** A reader with `SELECT` on a label can read the values of rows that row-level security hides from it. It does so through errors in its own `WHERE` clause, one yes-or-no question per query. Microsoft documents this side channel, and no predicate shape or setting closes it. The AGE and plain PostgreSQL stores close it: their threat model lists "learn a hidden row's value from an error" among the things a reader cannot do (`test_an_error_in_a_reader_where_clause_cannot_reveal_a_hidden_row`). A SQL Server store would have to drop that promise for every label with a row ACL, so governed-ontology does not ship one.

Three more findings would each cost features, though none of them alone would rule the store out:

- **Edges need endpoint copies and an inline predicate.** A security predicate cannot read an edge's `$from_id` or `$to_id`. `MATCH` joins edges to their endpoints with an outer join, so with node policies alone it returns edges whose endpoint is hidden, with `NULL` in place of the hidden end.
- **`SHORTEST_PATH` does not run** once a table in the path has a security policy: the query fails to compile. It fails closed, so nothing leaks, but no reader gets paths.
- **No system-versioned temporal tables.** Node and edge tables cannot be temporal. History would have to use the `_valid_from` and `_valid_to` columns the other stores use, filtered by the policy.

## What was measured

[`bench/sqlserver/probe.sql`](../bench/sqlserver/probe.sql) builds a small synthetic graph and probes it as a reader. Its output is in [`bench/sqlserver/probe.out`](../bench/sqlserver/probe.out). Measured on SQL Server 2022 CU28 (16.0.4335.5), Developer Edition, in the `mcr.microsoft.com/mssql/server:2022-latest` Linux container.

The graph: `Customer` nodes carry a row ACL in `_acl`, as the AGE store stores it, and a filter predicate `_acl IS NULL OR IS_ROLEMEMBER(_acl) = 1` decides who sees them. `sales_north` belongs to `region_north`, so it sees Ada, Cy, Eve (no ACL) and Fay, but not Brook or Dee. `Knows` edges run Ada → Brook → Cy → Dee → Fay and Ada → Eve → Cy. `Bought` edges run from Ada and Brook to `Product` nodes.

| Question | Result as `sales_north` | Consequence |
| --- | --- | --- |
| Does a label grant hold for graph tables? | Yes. A user without `SELECT` gets "The SELECT permission was denied" on any `MATCH` that names the table | Label readers map to `GRANT SELECT`, as on PostgreSQL |
| Does a role-based filter predicate hold for node tables? | Yes. `SELECT` and `MATCH` return Ada, Cy, Eve and Fay only. `count(*)` counts only those | Row ACLs map to `IS_ROLEMEMBER` |
| Can a predicate read an edge's endpoints? | No. `$from_id` is a syntax error in `CREATE SECURITY POLICY`. The internal `from_id_…` column is refused ("Cannot access internal graph column"). A computed column over `$from_id` is refused too | The loader would have to copy each endpoint's graph id into ordinary columns (`_from`, `_to`) |
| With node policies only, does `MATCH` hide edges to hidden nodes? | **No.** `MATCH(a-(k)->b)` returns `Ada->NULL`, `NULL->Cy`, `NULL->Fay`. `MATCH` over `Bought` returns `NULL->Widget`, `NULL->Gadget` (Brook's purchases). The edge table shows every `$from_id`/`$to_id` pair | The plan joins edges to nodes with **Left Outer Join**: the engine assumes every edge's ends exist, which row-level security breaks |
| Does an edge predicate that looks the endpoint up in the node table fix it? | No. Inside a predicate, the node table's own policy is not applied, so every endpoint "exists" | Each edge predicate has to repeat both endpoint labels' checks inline: their grant (`HAS_PERMS_BY_NAME`) and their row ACL |
| With the inline edge predicate? | Yes. `MATCH` returns `Eve->Cy`, `Ada->Eve` and `Ada->Widget` only. The edge table shows only those rows | Edges can be hidden unless both ends are visible, as on PostgreSQL |
| `SHORTEST_PATH` under a policy | Fails to compile: "The multi-part identifier "b" could not be bound" (or "k" when only the edge table has a policy). Works with the policies off | No path queries for anyone while policies are on |
| An error in the reader's own `WHERE` clause | **Leaks.** `WHERE 1/(CASE WHEN name = 'Brook' THEN 0 ELSE 1 END) = 1` raises "Divide by zero" although Brook is hidden; with `'Zed'` (no such row) it does not. `WHERE id = 2 AND name LIKE 'B%'` in the same form tells the first letter of a hidden row. A failed conversion leaks the same way; the message masks the value, but the error itself is the answer | See [why it cannot be closed](#why-the-error-channel-cannot-be-closed) |
| The same error in the select list | No error: the select list runs after the filter | Only conditions leak, which is enough |
| Temporal tables | "A node or edge table cannot be created as or altered to a temporal table" | `as_of` would use valid-time columns, as the other stores do |
| Metadata | `sys.partitions` shows 6 rows in `Customer` to a reader that sees 4. The graph ids it sees (0, 2, 4, 5) have gaps. Policy names and predicate text are hidden from it | Row counts leak, as `reltuples` does on PostgreSQL |
| Statistics | `sys.dm_db_stats_histogram` returns no rows to the reader. `DBCC SHOW_STATISTICS` is refused: "does not have permission" | No leak through statistics |
| `sa` and `dbo` | Subject to the policy: `sa` sees only Eve | The loader needs an exemption written into every predicate; SQL Server has no `BYPASSRLS` |

## Why the error channel cannot be closed

The plan for the seek shows the order. The reader's condition runs inside the index seek, and the policy's filter runs after it:

```text
Stream Aggregate(Count(*))
  Filter(WHERE: _acl IS NULL OR is_rolemember(_acl) = 1)            <- the security predicate
    Clustered Index Seek(SEEK: id = 2,
                         WHERE: 1 / CASE WHEN name LIKE 'B%' ...)   <- the reader's condition
```

The optimizer may evaluate the reader's condition on a row before the policy rejects it. Microsoft's own page says so: "It's possible to cause information leakage by using carefully crafted queries that use errors to exfiltrate data", with `SELECT 1/(SALARY-100000) FROM PAYROLL WHERE NAME='John Doe'` as the example ([Row-level security, Microsoft Learn](https://learn.microsoft.com/en-us/sql/relational-databases/security/row-level-security)).

PostgreSQL closes this with `LEAKPROOF`: under row-level security, the planner runs a reader's function before the policy only if the function is marked leakproof, and division or a cast is not. SQL Server has no such marking and no hint that pins the security predicate first. A reader of governed-ontology may run any query its grants allow, so whatever it can write in a `WHERE` clause is in scope. With one query per bit, a few dozen queries recover a hidden name.

Ways around it, and why they do not fit:

- **Readers only call fixed procedures**, never their own T-SQL. The procedures' owner would then decide what is visible, not the policy, and readers would lose `MATCH`, which is the point of graph tables.
- **Readers read a multi-statement function that copies the visible rows first.** The copy runs before the reader's condition, but the result is no longer a node or edge table, so `MATCH` does not work on it.
- **Only label grants, no row ACLs.** `GRANT SELECT` itself is solid. But edge visibility still depends on a predicate, so the same error channel would leak a hidden edge's own properties. The store would offer less than the two PostgreSQL stores while still leaking.

## What would carry over

If the error channel ever closes, most of the design maps directly:

| governed-ontology | SQL Server |
| --- | --- |
| Label table | `CREATE TABLE … AS NODE` / `AS EDGE` in the graph's schema |
| Readers | `GRANT SELECT` to database roles; `apply` revokes the rest |
| Row ACL | Filter predicate `_acl IS NULL OR IS_ROLEMEMBER(_acl) = 1`, an inline function `WITH SCHEMABINDING` |
| Edge needs both ends | Loader-written `_from`, `_to`; the edge's predicate repeats both endpoint labels' grant and ACL checks inline |
| `as_of`, `known_at` | `_valid_from`, `_valid_to`, `_loaded_at` columns, read from `SESSION_CONTEXT` in the predicate |
| Owner bypasses RLS | Not available: every predicate needs an explicit exemption for the loader |
| Paths | `MATCH` with fixed hops only; `SHORTEST_PATH` does not compile under a policy |

Things to recheck then: whether `SHORTEST_PATH` compiles under a policy, and whether `MATCH` still joins endpoints with an outer join.

## Licence and test setup

- The container needs `ACCEPT_EULA=Y` and an edition in `MSSQL_PID`. Microsoft: "By passing the value Y to the environment variable ACCEPT_EULA and an edition value to MSSQL_PID, you express that you have a valid and existing license for the edition and version of SQL Server that you intend to use" ([Deploy SQL Server Linux containers](https://learn.microsoft.com/en-us/sql/linux/sql-server-linux-docker-container-deployment)).
- The probe used `MSSQL_PID=Developer`. Developer Edition is free and licensed for development and test, not production (Microsoft's editions page; not re-checked against the licence text for this page). A CI job on that image would have counted as test use. Production would need Standard or Enterprise, which also have node tables and row-level security.

To reproduce, on a machine with Docker:

```bash
docker run -d --name go-mssql -e ACCEPT_EULA=Y -e MSSQL_PID=Developer \
  -e "MSSQL_SA_PASSWORD=$PASSWORD" mcr.microsoft.com/mssql/server:2022-latest
docker exec -i go-mssql /opt/mssql-tools18/bin/sqlcmd -C -S localhost -U sa -P "$PASSWORD" -W \
  < bench/sqlserver/probe.sql
docker rm -f go-mssql
```

The script creates and drops its own database, `go_probe`.
