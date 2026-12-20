"""Export the relations Auto Ontology found from its store database, for score.py.

    python bench/auto_ontology/export.py STORE_DSN OUT.json

fks: column__foreign_key (declared plus those compile accepted);
semantic_fks: column__semantic_fk (column -> another table's column attribute).
Both are "schema.table.column" pairs.
"""
import json
import sys

import psycopg

dsn, out = sys.argv[1:3]
COL = """catalog_column {c} JOIN catalog_table {t} ON {t}.id = {c}.table_id
         JOIN catalog_schema {s} ON {s}.id = {t}.schema_id"""
with psycopg.connect(dsn) as conn:
    fks = [dict(src=a, dst=b) for a, b in conn.execute(
        f"SELECT s1.name||'.'||t1.name||'.'||c1.name, s2.name||'.'||t2.name||'.'||c2.name "
        f"FROM column__foreign_key f JOIN {COL.format(c='c1', t='t1', s='s1')} ON c1.id = f.source_column_id "
        f"JOIN {COL.format(c='c2', t='t2', s='s2')} ON c2.id = f.target_column_id ORDER BY 1")]
    sfks = [dict(src=a, dst=b) for a, b in conn.execute(
        f"SELECT s.name||'.'||t.name||'.'||c.name, ss.name||'.'||tt.name||'.'||ca.source_column "
        f"FROM column__semantic_fk f JOIN {COL.format(c='c', t='t', s='s')} ON c.id = f.column_id "
        f"JOIN column_attribute ca ON ca.id = f.attribute_id JOIN catalog_table tt ON tt.id = ca.table_id "
        f"JOIN catalog_schema ss ON ss.id = tt.schema_id ORDER BY 1")]
with open(out, "w", encoding="utf-8") as f:
    json.dump({"fks": fks, "semantic_fks": sfks}, f, indent=1)
print(f"{len(fks)} FKs, {len(sfks)} semantic FKs -> {out}")
