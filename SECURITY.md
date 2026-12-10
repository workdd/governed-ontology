# Security policy

governed-ontology decides which rows of a graph each PostgreSQL role can read. A way for a role to read, count or change what its spec does not allow is a security bug.

## Supported versions

| Version | Supported |
| --- | --- |
| 0.1.x | Yes |

The project is alpha. Fixes go into the next release; there are no backports.

## Reporting a vulnerability

Report it privately through [GitHub's private vulnerability reporting](https://github.com/workdd/governed-ontology/security/advisories/new). Do not open a public issue or pull request for it.

Please include:

- PostgreSQL and Apache AGE versions
- the spec (`ontology.yaml`) or the smallest one that shows the problem
- the role, the query, and the rows it returned that it should not have

The maintainer aims to answer within seven days. Once a fix is released, the advisory is published with credit, unless you ask not to be named.

## In scope

- A reader role seeing a row, an edge, a path or a property value that the applied spec hides from it
- A role keeping access that `apply` should have taken away
- A role certifying, applying or forging an approval of an ontology version outside the governance rules
- `audit` reporting no leak when there is one

## Out of scope

What the [threat model](docs/security.md#threat-model) lists as trusted or as still visible to a reader: superusers and table owners bypassing RLS, roles in `vle_roles` walking the whole graph, and catalog metadata such as approximate row counts, label names, policy text and role names.
