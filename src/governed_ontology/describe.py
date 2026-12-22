"""Draft what labels and properties mean, and business terms on them, for a reviewer to approve.

Column comments are used first. An LLM fills only slots that are still empty, so text a
person wrote or kept is never replaced. The LLM sees table and column names, types, keys
and comments; example values only when the caller opts in. A term is shown to a role only
when it can read every label the term lists, so every label a term's text names is added
to its labels: that narrows who sees the term, never widens it.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Protocol

from .infer import column_samples
from .introspect import Table
from .judge import DEFAULT_MODEL, NAMING_MAX_TABLES, NO_CREDENTIALS, LLMCallError, _sdk, catalog_entry
from .spec import (
    AGGREGATES,
    DERIVED_OPS,
    IDENT,
    OPERATORS,
    TIME_GRAINS,
    Label,
    Meaning,
    Metric,
    Rule,
    Spec,
    SpecError,
    Term,
    meaning_may_name,
    mentioned_labels,
)

BATCH_TABLES = 30
TERMS_MAX_LABELS = NAMING_MAX_TABLES
SAMPLES_PER_COLUMN = 3


class Describer(Protocol):
    name: str

    def labels(self, prompt_tables: list[Table], spec: Spec,
               samples: dict[str, dict[str, list[str]]] | None) -> dict[str, dict]: ...

    def terms(self, spec: Spec, existing: list[str], labels: list[str] | None = None) -> list[dict]: ...

    # optional: def definitions(self, spec, existing, labels=None) -> {"rules": [...], "metrics": [...],
    #                                                                 "derived": [...]}, as DEFINITIONS_SCHEMA


class NoDescriber:
    """Stands in when no LLM is configured: column comments are still used."""

    name = "none"

    def labels(self, prompt_tables, spec, samples):
        return {}

    def terms(self, spec, existing, labels=None):
        return []


# ---- filling a spec ---------------------------------------------------
def _needs(l: Label) -> bool:
    m = l.meaning or Meaning()
    return not m.description or not m.synonyms or any(p not in m.properties for p in l.properties)


def _names_others(spec: Spec, l: Label, text: str, where: str, notes: list[str]) -> bool:
    other = sorted(mentioned_labels(text, spec) - meaning_may_name(l))
    if other:
        notes.append(f"describe: {where} names other labels {other}, left empty")
    return bool(other)


def missing(l: Label) -> dict[str, Any]:
    """What l's meaning still lacks; empty when nothing. Synonyms are welcome but not missed."""
    m = l.meaning or Meaning()
    props = [p for p in l.properties if p not in m.properties]
    return ({"description": True} if not m.description else {}) | ({"properties": props} if props else {})


def _by(m: Meaning, source: str) -> None:
    parts = [p for p in (m.by or "").split("+") if p]
    if source not in parts:
        parts.append(source)
    m.by = "+".join(parts)


def _groups(spec: Spec, max_labels: int) -> list[list[str]]:
    """Labels split into groups of connected vertices and their edges, packed up to max_labels."""
    parent = {n: n for n in spec.labels}

    def find(n: str) -> str:
        while parent[n] != n:
            parent[n] = parent[parent[n]]
            n = parent[n]
        return n

    for e in spec.edges():
        for end in (e.from_label, e.to_label):
            parent[find(end)] = find(e.name)
    comps: dict[str, list[str]] = {}
    for n in spec.labels:
        comps.setdefault(find(n), []).append(n)
    out: list[list[str]] = []
    for comp in sorted(comps.values(), key=lambda c: (-len(c), c)):
        target = next((g for g in out if len(g) + len(comp) <= max_labels), None)
        if target is None:
            out.append(list(comp))
        else:
            target.extend(comp)
    return out


def fill_meaning(spec: Spec, tables: dict[str, Table], describer: Describer, conn=None, schema: str = "",
                 send_samples: bool = False) -> list[str]:
    """Fill empty meaning slots and add new terms to spec. Returns notes; on a failed call spec is unchanged."""
    work = copy.deepcopy(spec)
    notes: list[str] = []

    # 1. column comments
    for l in work.labels.values():
        t = tables.get(l.table)
        if t is None:
            continue
        for p in l.properties:
            text = t.comments.get(p)
            m = l.meaning or Meaning()
            if text and p not in m.properties and not _names_others(work, l, text, f"comment on {l.table}.{p}", notes):
                m.properties[p] = text[:1000]
                _by(m, "comment")
                l.meaning = m

    # 2. the LLM, a batch of tables at a time, each with the labels that read it
    wanted = sorted({l.table for l in work.labels.values() if _needs(l) and l.table in tables})
    for i in range(0, len(wanted), BATCH_TABLES):
        batch = [tables[n] for n in wanted[i:i + BATCH_TABLES]]
        samples = None
        if send_samples and conn is not None:
            samples = {t.name: {c: column_samples(conn, *t.source(schema), c, SAMPLES_PER_COLUMN)
                                for c in {p for l in work.labels.values() if l.table == t.name for p in l.properties}}
                       for t in batch}
        shown = {t.name for t in batch}
        for name, answer in describer.labels(batch, work, samples).items():
            l = work.labels.get(name)
            if l is None or l.table not in shown:
                notes.append(f"describe: {name} is not a label on these tables, ignored")
                continue
            m = l.meaning or Meaning()
            filled = False
            desc = str(answer.get("description") or "")[:1000]
            if not m.description and desc and not _names_others(work, l, desc, f"{name} description", notes):
                m.description, filled = desc, True
            raw = answer.get("synonyms") or []
            syns = [str(s) for s in ([raw] if isinstance(raw, str) else raw) if s][:20]
            if not m.synonyms and syns and not _names_others(work, l, "\n".join(syns), f"{name} synonyms", notes):
                m.synonyms, filled = syns, True
            for p, text in (answer.get("properties") or {}).items():
                if p not in l.properties:
                    notes.append(f"describe: {name}.{p} is not a property, ignored")
                elif p not in m.properties and text and not _names_others(work, l, str(text), f"{name}.{p}", notes):
                    m.properties[p], filled = str(text)[:1000], True
            if filled:
                _by(m, describer.name)
                l.meaning = m

    # 3. terms, one call per group of connected labels
    known = [f"{k} ({t.name})" for k, t in work.terms.items()]
    groups = [None] if len(work.labels) <= TERMS_MAX_LABELS else _groups(work, TERMS_MAX_LABELS)
    proposals: list[dict] = []
    for g in groups:
        proposals += describer.terms(work, known, g)
    names = {t.name.casefold() for t in work.terms.values()}
    for p in proposals:
        key = str(p.get("key") or "")
        if not IDENT.match(key):
            notes.append(f"describe: term {key!r} is not an identifier, ignored")
            continue
        if key in work.terms or str(p.get("name") or "").casefold() in names:
            notes.append(f"describe: term {key} repeats an existing term, ignored")
            continue
        unknown = [n for n in p.get("labels") or [] if n not in work.labels]
        if unknown:
            notes.append(f"describe: term {key} names unknown labels {unknown}, ignored")
            continue
        try:
            t = Term.from_dict(key, {k: v for k, v in p.items() if k != "key" and v not in (None, "", [])})
        except SpecError as e:
            notes.append(f"describe: {e}, ignored")
            continue
        more = sorted(mentioned_labels(t.text(), work) - set(t.labels))
        t.labels += more
        if not t.labels or not t.name or not t.definition:
            notes.append(f"describe: term {key} has no labels, name or definition, ignored")
            continue
        t.by = describer.name
        work.terms[key] = t
        names.add(t.name.casefold())
        if more:
            notes.append(f"describe: term {key} also needs {more}: its text names them")

    # 4. rules and metrics, each kept only when the spec still validates with it
    if hasattr(describer, "definitions"):
        _draft_definitions(work, describer, groups, notes)

    work.validate()
    spec.labels, spec.terms, spec.rules, spec.metrics = work.labels, work.terms, work.rules, work.metrics
    return notes


def _value(kind: str, text: str) -> Any:
    """A drafted rule value, typed by its kind."""
    def number(t: str) -> int | float:
        t = t.strip()
        return int(t) if re.fullmatch(r"-?\d+", t) else float(t)
    if kind == "none":
        return None
    if kind == "number":
        return number(text)
    if kind == "boolean":
        return text.strip().lower() == "true"
    if kind in ("text_list", "number_list"):
        items = [x.strip() for x in text.split(",") if x.strip()]
        return [number(x) for x in items] if kind == "number_list" else items
    return text


def _draft_rule(d: dict) -> dict:
    out = {"label": d.get("label")}
    if d.get("field"):
        out |= {"field": d["field"], "operator": d.get("operator")}
        value = _value(str(d.get("value_kind") or "text"), str(d.get("value") or ""))
        if value is not None:
            out["value"] = value
    if d.get("all"):
        out["all"] = list(d["all"])
    if d.get("description"):
        out["description"] = d["description"]
    return out


def _draft_metric(d: dict) -> dict:
    out = {k: d[k] for k in ("label", "aggregate", "field", "time_field", "time_grain", "unit_field", "description")
           if d.get(k)}
    for k in ("via", "group_by"):
        if d.get(k):
            out[k] = list(d[k])
    rules = list(d.get("filter_rules") or [])
    if rules:
        out["filter_rule"] = rules[0] if len(rules) == 1 else rules
    return out


def _draft_definitions(work: Spec, describer, groups: list, notes: list[str]) -> None:
    existing = sorted(work.rules) + sorted(work.metrics)
    drafts: dict[str, list[dict]] = {"rules": [], "metrics": [], "derived": []}
    for g in groups:
        got = describer.definitions(work, existing, g)
        for k in drafts:
            drafts[k] += list(got.get(k) or [])
    plan = [("rules", Rule, _draft_rule, work.rules), ("metrics", Metric, _draft_metric, work.metrics),
            ("derived", Metric, lambda d: {"derived": {"op": d.get("op"), "of": list(d.get("of") or [])}}
             | ({"description": d["description"]} if d.get("description") else {}), work.metrics)]
    for kind, cls_, shape, into in plan:
        for d in drafts[kind]:
            key = str(d.get("key") or "")
            if not IDENT.match(key):
                notes.append(f"describe: {kind[:-1]} {key!r} is not an identifier, ignored")
                continue
            if key in work.rules or key in work.metrics:
                notes.append(f"describe: {key} repeats an existing rule or metric, ignored")
                continue
            try:
                item = cls_.from_dict(key, shape(d))
                item.by = describer.name
                into[key] = item
                work._validate_definitions()
            except (SpecError, ValueError) as e:
                into.pop(key, None)
                notes.append(f"describe: {key} left out: {e}")


# ---- the LLM ----------------------------------------------------------
LABELS_SYSTEM = (
    "You describe a graph built from relational tables, for business users and for AI agents that query it. "
    "For each label listed, write a one-sentence description of what one vertex or edge stands for, up to "
    "five synonyms a business user might say instead, and a short description of each property. "
    "Describe meaning, not storage: say what a value means, not its type. Use only what the names, types, "
    "keys, comments and example values show; leave a description empty rather than guess. "
    "A label may list words to avoid: they name other labels that some readers of this label may not see. "
    "Do not use them anywhere in that label's text, in any case or as common nouns; say it another way "
    "(for example 'a person who buys' rather than 'a person who places orders')."
)

LABELS_SCHEMA = {
    "type": "object",
    "properties": {
        "labels": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "description": {"type": "string"},
                    "synonyms": {"type": "array", "items": {"type": "string"}},
                    "properties": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"property": {"type": "string"}, "description": {"type": "string"}},
                            "required": ["property", "description"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": ["label", "description", "synonyms", "properties"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["labels"],
    "additionalProperties": False,
}

TERMS_SYSTEM = (
    "You propose business terms and metrics for a graph, the words people use when they ask questions of it, "
    "such as monthly revenue or active customer. For each: a key (a lowercase identifier), the name people say, "
    "a one-sentence definition, an expression over the label properties when it is a metric (empty otherwise), "
    "the labels it reads, and synonyms. List in labels every label the definition or expression uses. "
    "Name a label or its table, even as a common noun such as 'orders', only when the term reads it: every "
    "label named is added to labels, and the term is then shown only to roles that can read all of them. "
    "Propose only terms the labels support; do not repeat the existing terms. Return an empty list if none fit."
)

DEFINITIONS_SYSTEM = (
    "You propose governed business rules and metrics for a graph, so that agents compute numbers the same "
    "agreed way. Write label and via with the label names exactly as listed (such as Orders), never a display name. "
    "A rule is one condition on one label: a property, an operator and a value, or all of other "
    "rules on the same label. A metric is one aggregate over one label (count needs no field; count_distinct, "
    "sum, avg, min and max name a numeric property), optionally filtered by rules, grouped by properties, cut "
    "into periods of a date property (time_field with time_grain), and joined along edges listed in via (at "
    "most 3, starting at the metric's label) so that rules and group_by entries written Label.property can use "
    "the labels reached. When a property holds a unit such as a currency, set unit_field to it and put it in "
    "group_by. A derived metric is the ratio or difference of two metrics that group the same way, or the "
    "change or growth of one metric with a time_grain from one period to the next. Use only properties and "
    "edges listed; keep descriptions to the labels used. Propose a few that matter most to the business; do "
    "not repeat existing keys. Return empty lists if none fit."
)

_STR = {"type": "string"}
_LIST = {"type": "array", "items": {"type": "string"}}


def definitions_schema(spec: Spec, labels: list[str] | None = None) -> dict:
    """The answer's shape, with label and edge names limited to the labels shown."""
    shown = labels or list(spec.labels)
    vertices = [n for n in shown if not spec.labels[n].is_edge] or [n for n in shown]
    edges = [n for n in shown if spec.labels[n].is_edge]
    label = {"enum": vertices, "description": "the name of the graph label it is on, exactly as listed"}
    prop = {"type": "string", "description": "a property name of that label exactly as listed, or empty"}
    via = {"type": "array", "items": {"enum": edges} if edges else _STR,
           "description": "edge label names to follow from the label, in order; empty for none"}
    group = {"type": "array", "items": _STR,
             "description": "property names of the label, or Label.property for a label reached through via"}
    key = {"type": "string", "description": "a new lowercase identifier such as paid_orders"}
    return {
        "type": "object",
        "properties": {
            "rules": {"type": "array", "items": {"type": "object", "properties": {
                "key": key, "label": label, "field": prop,
                "operator": {"enum": ["", *OPERATORS], "description": "empty only when all is used"},
                "value_kind": {"enum": ["none", "text", "number", "boolean", "text_list", "number_list"],
                               "description": "none for is_null and not_null; a list kind for in and not_in"},
                "value": {"type": "string", "description": "the value; list items separated by commas"},
                "all": {"type": "array", "items": _STR, "description": "keys of other rules on the same label"},
                "description": _STR},
                "required": ["key", "label", "field", "operator", "value_kind", "value", "all", "description"],
                "additionalProperties": False}},
            "metrics": {"type": "array", "items": {"type": "object", "properties": {
                "key": key, "label": label, "aggregate": {"enum": list(AGGREGATES)}, "field": prop,
                "filter_rules": {"type": "array", "items": _STR, "description": "keys of rules to apply"},
                "via": via, "group_by": group, "time_field": prop,
                "time_grain": {"enum": ["", *TIME_GRAINS]}, "unit_field": prop, "description": _STR},
                "required": ["key", "label", "aggregate", "field", "filter_rules", "via", "group_by",
                             "time_field", "time_grain", "unit_field", "description"],
                "additionalProperties": False}},
            "derived": {"type": "array", "items": {"type": "object", "properties": {
                "key": key, "op": {"enum": list(DERIVED_OPS)},
                "of": {"type": "array", "items": _STR, "description": "keys of the metrics it combines"},
                "description": _STR},
                "required": ["key", "op", "of", "description"], "additionalProperties": False}},
        },
        "required": ["rules", "metrics", "derived"],
        "additionalProperties": False,
    }


TERMS_SCHEMA = {
    "type": "object",
    "properties": {
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "key": {"type": "string"},
                    "name": {"type": "string"},
                    "definition": {"type": "string"},
                    "expr": {"type": "string"},
                    "labels": {"type": "array", "items": {"type": "string"}},
                    "synonyms": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["key", "name", "definition", "expr", "labels", "synonyms"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["terms"],
    "additionalProperties": False,
}


def _label_line(l: Label) -> str:
    what = f"edge {l.from_label} -> {l.to_label}" if l.is_edge else "vertex"
    line = f"- {l.name} ({what}, table {l.table}): properties {', '.join(l.properties) or 'none'}"
    if l.meaning and l.meaning.description:
        line += f"; described as: {l.meaning.description}"
    return line


def _avoid(l: Label, spec: Spec) -> list[str]:
    """Words l's meaning may not use: the names of other labels, and the tables that name them."""
    allowed = meaning_may_name(l)
    vertex_tables = {v.table for v in spec.labels.values() if not v.is_edge}
    own_tables = {spec.labels[n].table for n in allowed if n in spec.labels}
    words = set()
    for o in spec.labels.values():
        if o.name in allowed:
            continue
        words.add(o.name)
        if (not o.is_edge or o.table not in vertex_tables) and o.table not in own_tables:
            words.add(o.table)
    return sorted(words)


def labels_prompt(prompt_tables: list[Table], spec: Spec, samples: dict[str, dict[str, list[str]]] | None) -> str:
    shown = {t.name for t in prompt_tables}
    lines = []
    for l in spec.labels.values():
        if l.table in shown:
            avoid = _avoid(l, spec)
            lines.append(_label_line(l) + (f"; avoid: {', '.join(avoid)}" if avoid else ""))
    parts = ["Tables:\n" + "\n".join(catalog_entry(t) for t in prompt_tables),
             "Labels to describe:\n" + "\n".join(lines)]
    if samples:
        lines = [f"  {t}.{c}: {', '.join(v)}" for t, cols in samples.items() for c, v in sorted(cols.items()) if v]
        if lines:
            parts.append("Example values:\n" + "\n".join(lines))
    return "\n\n".join(parts)


def terms_prompt(spec: Spec, existing: list[str], labels: list[str] | None) -> str:
    chosen = [spec.labels[n] for n in labels] if labels else list(spec.labels.values())
    if spec.store == "postgres":
        lang = ("Write expr as PostgreSQL SQL over the label tables: schema " + spec.graph + ", one table per "
                "label named after it, properties in a jsonb column, such as "
                "SELECT sum((properties->>'quantity')::numeric) FROM " + spec.graph + ".\"Orders\".")
    else:
        lang = ("Write expr as an openCypher query over the labels, such as "
                "MATCH (o:Orders) RETURN sum(o.quantity).")
    parts = [lang, "Labels:\n" + "\n".join(_label_line(l) for l in chosen)]
    if existing:
        parts.append("Existing terms (do not repeat):\n" + "\n".join(f"- {e}" for e in existing))
    return "\n\n".join(parts)


def definitions_prompt(spec: Spec, existing: list[str], labels: list[str] | None) -> str:
    chosen = [spec.labels[n] for n in labels] if labels else list(spec.labels.values())
    parts = ["Labels:\n" + "\n".join(_label_line(l) for l in chosen)]
    if existing:
        parts.append("Existing rules and metrics (do not repeat):\n" + "\n".join(f"- {e}" for e in existing))
    return "\n\n".join(parts)


class ClaudeDescriber:
    """Describe labels and propose terms with Claude. A failed call raises."""

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "low", client=None):
        if client is None:
            try:
                import anthropic
            except ImportError as e:  # pragma: no cover - depends on the optional extra
                raise RuntimeError("install the llm extra: pip install 'governed-ontology[llm]'") from e
            client = anthropic.Anthropic()
        self.client, self.model, self.effort = client, model, effort
        self.name = f"llm:{model}"

    def _ask(self, system: str, content: str, schema: dict) -> dict:
        anthropic = _sdk()
        try:
            response = self.client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=system,
                messages=[{"role": "user", "content": content}],
                output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except TypeError as e:
            if "authentication method" in str(e):
                raise RuntimeError(NO_CREDENTIALS) from e
            raise
        except LLMCallError as e:
            raise RuntimeError(str(e)) from e
        except anthropic.APIError as e:
            raise RuntimeError(f"API error: {type(e).__name__}") from e
        if response.stop_reason in ("refusal", "max_tokens"):
            raise RuntimeError(f"no usable answer ({response.stop_reason})")
        text = next((b.text for b in response.content if b.type == "text"), None)
        try:
            data = json.loads(text or "")
        except ValueError as e:
            raise RuntimeError("unreadable answer") from e
        self.name = f"llm:{response.model}"
        return data

    def labels(self, prompt_tables: list[Table], spec: Spec,
               samples: dict[str, dict[str, list[str]]] | None) -> dict[str, dict]:
        data = self._ask(LABELS_SYSTEM, labels_prompt(prompt_tables, spec, samples), LABELS_SCHEMA)
        try:
            return {str(a["label"]): {"description": a["description"], "synonyms": list(a["synonyms"]),
                                      "properties": {str(p["property"]): p["description"] for p in a["properties"]}}
                    for a in data["labels"]}
        except (KeyError, TypeError) as e:
            raise RuntimeError("unreadable answer") from e

    def definitions(self, spec: Spec, existing: list[str], labels: list[str] | None = None) -> dict[str, list]:
        data = self._ask(DEFINITIONS_SYSTEM, definitions_prompt(spec, existing, labels),
                         definitions_schema(spec, labels))
        if not isinstance(data, dict) or any(not isinstance(data.get(k), list) for k in ("rules", "metrics", "derived")):
            raise RuntimeError("unreadable answer")
        return data

    def terms(self, spec: Spec, existing: list[str], labels: list[str] | None = None) -> list[dict]:
        data = self._ask(TERMS_SYSTEM, terms_prompt(spec, existing, labels), TERMS_SCHEMA)
        try:
            return [{"key": t["key"], "name": t["name"], "definition": t["definition"], "expr": t["expr"] or None,
                     "labels": list(t["labels"]), "synonyms": list(t["synonyms"])} for t in data["terms"]]
        except (KeyError, TypeError) as e:
            raise RuntimeError("unreadable answer") from e
