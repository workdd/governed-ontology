"""LLM judges for value-only relation candidates, and LLM proposers of relations.

The judge sees table and column names, types and comments. Example values are
sent only when the caller opts in, because a governance tool should not move
source data to a third party by default.
"""

from __future__ import annotations

import json

from .infer import Candidate, Proposal, Verdict, describe
from .introspect import Table

DEFAULT_MODEL = "claude-opus-5-5"

SYSTEM = (
    "You review database schemas. Decide whether a column holds references to the primary key of "
    "another table, i.e. whether it is an undeclared foreign key. The values of the column are known "
    "to be contained in that key; the question is whether that is by meaning or by coincidence, "
    "for example small integers such as counts, ratings or flags that happen to fit an id range. "
    "Judge from names, types, comments and, when given, example values. Keep the reason to one sentence."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "related": {"type": "boolean"},
        "confidence": {"type": "number", "description": "0 to 1"},
        "reason": {"type": "string"},
    },
    "required": ["related", "confidence", "reason"],
    "additionalProperties": False,
}


def prompt(c: Candidate, child: Table, parent: Table, samples: list[str] | None) -> str:
    parts = [
        describe(child),
        describe(parent),
        f"Candidate: {c.child}.{c.column} -> {c.parent}.{c.parent_key}",
        f"{c.contained} of {c.distinct} distinct values of {c.child}.{c.column} exist in {c.parent}.{c.parent_key}.",
    ]
    if samples:
        parts.append(f"Example values of {c.child}.{c.column}: {', '.join(samples)}")
    parts.append(f"Is {c.child}.{c.column} a reference to {c.parent}?")
    return "\n\n".join(parts)


NO_CREDENTIALS = "no Anthropic credentials (run `ant auth login` or set ANTHROPIC_API_KEY), not judged"


class ClaudeJudge:
    """Judge with Claude through the official SDK. Needs `pip install governed-ontology[llm]`."""

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "low", client=None):
        if client is None:
            try:
                import anthropic
            except ImportError as e:  # pragma: no cover - depends on the optional extra
                raise RuntimeError("install the llm extra: pip install 'governed-ontology[llm]'") from e
            client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or an `ant auth login` profile
        self.client = client
        self.model = model
        self.effort = effort

    def judge(self, c: Candidate, child: Table, parent: Table, samples: list[str] | None) -> Verdict:
        import anthropic

        name = f"claude:{self.model}"
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=2000,
                system=SYSTEM,
                messages=[{"role": "user", "content": prompt(c, child, parent, samples)}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": SCHEMA}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except TypeError as e:
            # the SDK raises TypeError, not AuthenticationError, when no credentials are configured
            if "authentication method" not in str(e):
                raise
            return Verdict(False, 0.0, NO_CREDENTIALS, name, True)
        except anthropic.AuthenticationError:
            return Verdict(False, 0.0, NO_CREDENTIALS, name, True)
        except anthropic.RateLimitError:
            return Verdict(False, 0.0, "rate limited, not judged", name, True)
        except anthropic.APIStatusError as e:
            return Verdict(False, 0.0, f"API error {e.status_code}, not judged", name, True)
        except anthropic.APIConnectionError:
            return Verdict(False, 0.0, "network error, not judged", name, True)

        if response.stop_reason == "refusal":
            return Verdict(False, 0.0, "model declined, not judged", name, True)
        text = next((b.text for b in response.content if b.type == "text"), None)
        if text is None or response.stop_reason == "max_tokens":
            return Verdict(False, 0.0, "no answer, not judged", name, True)
        try:
            data = json.loads(text)
            return Verdict(bool(data["related"]), max(0.0, min(1.0, float(data["confidence"]))),
                           str(data["reason"]), f"claude:{response.model}")
        except (ValueError, KeyError, TypeError):
            return Verdict(False, 0.0, "unreadable answer, not judged", name, True)


PROPOSE_SYSTEM = (
    "You map relational schemas. Given one table and a catalog of all tables, list the columns of that table "
    "that reference rows of a table in the catalog: undeclared foreign keys. Real schemas use prefixes, "
    "abbreviations, code tables and business keys, so read names, types, keys and comments, not only "
    "naming conventions. The referenced columns must be a primary key or a unique key listed in the catalog; "
    "a reference may span several columns (a composite key, e.g. a code group and a code). A table may "
    "reference itself (e.g. a parent or manager column). Leave out foreign keys that are already declared. "
    "Every proposal is checked against the data afterwards, so propose what the schema suggests, not only "
    "certainties, but do not guess at columns that are counts, amounts, flags or free text. "
    "Keep each reason to one sentence. Return an empty list when there is nothing."
)

PROPOSE_SCHEMA = {
    "type": "object",
    "properties": {
        "relations": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "columns": {"type": "array", "items": {"type": "string"}},
                    "parent_table": {"type": "string"},
                    "parent_columns": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "number", "description": "0 to 1"},
                    "reason": {"type": "string"},
                },
                "required": ["columns", "parent_table", "parent_columns", "confidence", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["relations"],
    "additionalProperties": False,
}


def catalog_entry(t: Table) -> str:
    keys = [f"primary key ({', '.join(t.primary_key)})"] if t.primary_key else []
    keys += [f"unique ({', '.join(k)})" for k in t.unique_keys]
    cols = ", ".join(f"{c} {t.column_types.get(c, ('?', ''))[0]}" for c in t.columns)
    fks = [f"declared fk ({', '.join(f.columns)}) -> {f.ref_table}" for f in t.foreign_keys]
    notes = [f"{c}: {n}" for c, n in t.comments.items()]
    line = f"- {t.name}: {cols}"
    for extra in (keys, fks):
        if extra:
            line += "; " + "; ".join(extra)
    if notes:
        line += "; comments: " + "; ".join(notes)
    return line


def propose_prompt(child: Table, tables: dict[str, Table], samples: dict[str, list[str]] | None) -> str:
    parts = ["Catalog:\n" + "\n".join(catalog_entry(t) for t in tables.values()),
             "Table to map:\n" + describe(child)]
    if child.foreign_keys:
        parts.append("Already declared: " + "; ".join(f"({', '.join(f.columns)}) -> {f.ref_table}"
                                                    for f in child.foreign_keys))
    if samples:
        parts.append("Example values:\n" + "\n".join(f"  {c}: {', '.join(v)}" for c, v in samples.items() if v))
    parts.append(f"Which columns of {child.name} reference another table?")
    return "\n\n".join(parts)


class ClaudeProposer:
    """Propose relations with Claude. A failed call raises; the caller skips that table."""

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "low", client=None):
        if client is None:
            try:
                import anthropic
            except ImportError as e:  # pragma: no cover - depends on the optional extra
                raise RuntimeError("install the llm extra: pip install 'governed-ontology[llm]'") from e
            client = anthropic.Anthropic()
        self.client, self.model, self.effort = client, model, effort
        self.name = f"claude:{model}"
        self.calls = 0

    def propose(self, child: Table, tables: dict[str, Table],
                samples: dict[str, list[str]] | None) -> list[Proposal]:
        import anthropic

        self.calls += 1
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=8000,
                system=PROPOSE_SYSTEM,
                messages=[{"role": "user", "content": propose_prompt(child, tables, samples)}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": PROPOSE_SCHEMA}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except TypeError as e:
            if "authentication method" in str(e):
                raise RuntimeError(NO_CREDENTIALS) from e
            raise
        except anthropic.APIError as e:
            raise RuntimeError(f"API error: {type(e).__name__}") from e
        if response.stop_reason in ("refusal", "max_tokens"):
            raise RuntimeError(f"no usable answer ({response.stop_reason})")
        text = next((b.text for b in response.content if b.type == "text"), None)
        try:
            data = json.loads(text or "")
            self.name = f"claude:{response.model}"
            return [Proposal(list(r["columns"]), str(r["parent_table"]), list(r["parent_columns"]),
                             max(0.0, min(1.0, float(r["confidence"]))), str(r["reason"]))
                    for r in data["relations"]]
        except (ValueError, KeyError, TypeError) as e:
            raise RuntimeError("unreadable answer") from e
