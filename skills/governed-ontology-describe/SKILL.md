---
name: governed-ontology-describe
description: >-
  Fill in the missing descriptions of a governed-ontology graph over MCP: find the labels and properties without one,
  write them from names and a few rows, and propose them for a person to approve. Use when asked to "fill in the
  descriptions" for a graph, or when its labels have no meaning yet.
license: Apache-2.0
---

# Filling in the descriptions of a graph

A graph built without a language model has labels and properties but not what they mean. You write that, as a proposal.
A person approves it. No API key is needed: you are the model.

Needs the graph's MCP server started with `governed-ontology mcp --graph GRAPH --allow-propose`. If `propose_descriptions`
is not among your tools, tell the user to add that option.

1. Call `missing_descriptions`. Nothing listed: say so and stop. `awaiting_approval` present: someone already proposed a
   version, so ask before you propose another.
2. Look at a few rows of each label with `query` (or `sql` on plain PostgreSQL) to see what its values mean. You see only
   the rows your role may read, and only the labels it may read are listed.
3. Write one plain sentence per label: what one row stands for. Write a short phrase per property: what the value means,
   not its type. Leave out what the names and values do not show. Do not guess.
   - Do not name other labels or their tables, except the two ends of an edge. Every reader of a label gets its text,
     including people who may not see the other one. The database refuses such text and says which word it was.
   - Do not quote values that identify a person.
4. Show the text to the user. When they agree, send all of it in one `propose_descriptions` call. Only empty slots are
   filled; approved text is never replaced.
5. Give the user the version number and the commands the tool returns: approve, apply, then load. Do not run them. The
   text reaches readers after the apply, and `status` calls the graph stale until the load. Someone other than the
   proposing role has to approve.
