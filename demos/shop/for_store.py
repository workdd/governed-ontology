"""Print the shop spec for another graph store, for the postgres and neo4j demos.

    python demos/shop/for_store.py postgres > /tmp/shop.yaml

Only what the store needs changes: it gets `store:`, and loses `policy.vle_roles`, which only Apache
AGE uses. Everything else (labels, readers, row ACL, terms) is the shop demo's own spec.
"""

import sys
from pathlib import Path

import yaml

store = sys.argv[1] if len(sys.argv) > 1 else ""
if store not in ("postgres", "neo4j"):
    sys.exit("usage: for_store.py postgres|neo4j")
spec = yaml.safe_load((Path(__file__).parent / "ontology.yaml").read_text(encoding="utf-8"))
spec["store"] = store
policy = spec.get("policy") or {}
policy.pop("vle_roles", None)
if policy:
    spec["policy"] = policy
else:
    spec.pop("policy", None)
sys.stdout.write(yaml.safe_dump(spec, sort_keys=False, allow_unicode=True))
