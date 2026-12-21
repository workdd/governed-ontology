"""Ontology spec: the YAML file that describes labels, sources, readers and governance."""

from __future__ import annotations

import copy
import dataclasses
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
MAX_DESCRIPTION = 1000
MAX_EXPR = 2000
MAX_SYNONYMS = 20


class SpecError(ValueError):
    pass


@dataclass
class RowAcl:
    column: str | None = None  # source column whose value names the role
    role: str | None = None  # template with {value}
    if_missing: str = "deny"  # a NULL column or no parent: "deny" (nobody) or "readers" (every reader of the label)
    from_edge: str | None = None  # edge label to a parent vertex whose row ACL this row takes instead

    def describe(self) -> str:
        return f"from {self.from_edge}" if self.from_edge else str(self.column)

    def role_for(self, value: Any) -> str | None:
        if value is None:
            return None
        return self.role.format(value=value)


def _text(where: str, value: Any, limit: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise SpecError(f"{where} must be a string")
    if len(value) > limit:
        raise SpecError(f"{where} is longer than {limit} characters")
    return value


def _synonyms(where: str, value: Any) -> list[str]:
    value = value or []
    if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in value):
        raise SpecError(f"{where}.synonyms must be a list of strings")
    if len(value) > MAX_SYNONYMS:
        raise SpecError(f"{where}.synonyms holds more than {MAX_SYNONYMS} entries")
    return list(value)


@dataclass
class Meaning:
    """What a label and its properties mean, for people and agents. Never decides access."""

    description: str | None = None
    synonyms: list[str] = field(default_factory=list)
    properties: dict[str, str] = field(default_factory=dict)  # property -> description
    by: str | None = None  # who wrote it: comment, llm:<model>, or both joined by +

    def is_empty(self) -> bool:
        return not (self.description or self.synonyms or self.properties)

    def text(self) -> str:
        return "\n".join([self.description or "", *self.synonyms, *self.properties.values()])

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.description:
            d["description"] = self.description
        if self.synonyms:
            d["synonyms"] = list(self.synonyms)
        if self.properties:
            d["properties"] = dict(self.properties)
        if self.by:
            d["by"] = self.by
        return d

    @classmethod
    def from_dict(cls, where: str, d: Any) -> Meaning:
        if not isinstance(d, dict):
            raise SpecError(f"{where}.meaning must be a mapping")
        extra = set(d) - {"description", "synonyms", "properties", "by"}
        if extra:
            raise SpecError(f"{where}: meaning may only hold description, synonyms, properties and by, "
                            f"not {sorted(extra)}")
        props = d.get("properties") or {}
        if not isinstance(props, dict):
            raise SpecError(f"{where}.meaning.properties must map a property to its description")
        return cls(
            description=_text(f"{where}.meaning.description", d.get("description"), MAX_DESCRIPTION) or None,
            synonyms=_synonyms(f"{where}.meaning", d.get("synonyms")),
            properties={str(k): v for k, v in props.items()
                        if _text(f"{where}.meaning.properties.{k}", v, MAX_DESCRIPTION)},
            by=_text(f"{where}.meaning.by", d.get("by"), 200),
        )


@dataclass
class Term:
    """A business term or metric and the labels its definition reads."""

    key: str
    name: str
    definition: str
    labels: list[str]
    expr: str | None = None  # read by agents, never run by the server
    synonyms: list[str] = field(default_factory=list)
    by: str | None = None

    def text(self) -> str:
        return "\n".join([self.key, self.name, self.definition, self.expr or "", *self.synonyms])

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name, "definition": self.definition}
        if self.expr:
            d["expr"] = self.expr
        d["labels"] = list(self.labels)
        if self.synonyms:
            d["synonyms"] = list(self.synonyms)
        if self.by:
            d["by"] = self.by
        return d

    @classmethod
    def from_dict(cls, key: str, d: Any) -> Term:
        where = f"term {key}"
        if not isinstance(d, dict):
            raise SpecError(f"{where} must be a mapping")
        extra = set(d) - {"name", "definition", "expr", "labels", "synonyms", "by"}
        if extra:
            raise SpecError(f"{where}: unknown keys {sorted(extra)}")
        labels = d.get("labels") or []
        if not isinstance(labels, list) or any(not isinstance(x, str) for x in labels):
            raise SpecError(f"{where}.labels must be a list of label names")
        return cls(
            key=key,
            name=_text(f"{where}.name", d.get("name"), 200) or "",
            definition=_text(f"{where}.definition", d.get("definition"), MAX_DESCRIPTION) or "",
            labels=list(labels),
            expr=_text(f"{where}.expr", d.get("expr"), MAX_EXPR) or None,
            synonyms=_synonyms(where, d.get("synonyms")),
            by=_text(f"{where}.by", d.get("by"), 200),
        )


OPERATORS = ("eq", "ne", "lt", "le", "gt", "ge", "in", "not_in", "is_null", "not_null")
AGGREGATES = ("count", "count_distinct", "sum", "avg", "min", "max")
TIME_GRAINS = ("day", "week", "month", "quarter", "year")
MAX_VIA = 3
DERIVED_OPS = {"ratio": 2, "difference": 2, "change": 1, "growth": 1}  # op -> number of input metrics


@dataclass
class Rule:
    """A reusable condition on one label: a field compared with a value, and/or other rules that must all hold."""

    key: str
    label: str
    field: str | None = None
    operator: str | None = None
    value: Any = None
    all: list[str] = dataclasses.field(default_factory=list)
    description: str | None = None
    by: str | None = None  # who wrote it: human, llm:<model>; nothing reads it to decide anything

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"label": self.label}
        if self.field is not None:
            d |= {"field": self.field, "operator": self.operator}
            if self.operator not in ("is_null", "not_null"):
                d["value"] = self.value
        if self.all:
            d["all"] = list(self.all)
        if self.description:
            d["description"] = self.description
        if self.by:
            d["by"] = self.by
        return d

    @classmethod
    def from_dict(cls, key: str, d: Any) -> Rule:
        where = f"rule {key}"
        if not isinstance(d, dict):
            raise SpecError(f"{where} must be a mapping")
        extra = set(d) - {"label", "field", "operator", "value", "all", "description", "by"}
        if extra:
            raise SpecError(f"{where}: unknown keys {sorted(extra)}")
        rules = d.get("all") or []
        if not isinstance(rules, list) or any(not isinstance(x, str) for x in rules):
            raise SpecError(f"{where}.all must be a list of rule keys")
        return cls(key=key, label=str(d.get("label") or ""), field=d.get("field"), operator=d.get("operator"),
                   value=d.get("value"), all=list(rules),
                   description=_text(f"{where}.description", d.get("description"), MAX_DESCRIPTION),
                   by=_text(f"{where}.by", d.get("by"), 200))


@dataclass
class Metric:
    """An aggregate over one label, optionally filtered by rules and grouped; computed as the caller.

    via names edges to follow from the label, so rules and group_by ("Label.property") may use the labels
    they reach; each row of the label still counts once per group.
    """

    key: str
    label: str
    aggregate: str
    field: str | None = None
    filter_rule: str | list[str] | None = None  # one rule key, or several that must all hold
    group_by: list[str] = dataclasses.field(default_factory=list)
    via: list[str] = dataclasses.field(default_factory=list)
    time_field: str | None = None  # since and until filter on it
    time_grain: str | None = None  # one group per period of time_field: day, week (from Monday), month, ...
    unit_field: str | None = None  # such as currency: values in different units are never combined
    description: str | None = None
    derived: dict[str, Any] | None = None  # {"op": ratio | difference | change | growth, "of": [metric, ...]}
    by: str | None = None  # who wrote it: human, llm:<model>; nothing reads it to decide anything

    def to_dict(self) -> dict[str, Any]:
        if self.derived is not None:
            return {"derived": {"op": self.derived.get("op"), "of": list(self.derived.get("of") or [])}} | (
                {"description": self.description} if self.description else {}) | ({"by": self.by} if self.by else {})
        d: dict[str, Any] = {"label": self.label, "aggregate": self.aggregate}
        for k in ("field", "filter_rule", "time_field", "time_grain", "unit_field", "description", "by"):
            if getattr(self, k):
                d[k] = getattr(self, k)
        if self.group_by:
            d["group_by"] = list(self.group_by)
        if self.via:
            d["via"] = list(self.via)
        return d

    @property
    def filter_rules(self) -> list[str]:
        if self.filter_rule is None:
            return []
        return [self.filter_rule] if isinstance(self.filter_rule, str) else list(self.filter_rule)

    @classmethod
    def from_dict(cls, key: str, d: Any) -> Metric:
        where = f"metric {key}"
        if not isinstance(d, dict):
            raise SpecError(f"{where} must be a mapping")
        if "derived" in d:
            if set(d) - {"derived", "description", "by"}:
                raise SpecError(f"{where}: a derived metric takes only derived and description, "
                                f"not {sorted(set(d) - {'derived', 'description', 'by'})}")
            der = d["derived"]
            if not isinstance(der, dict) or set(der) - {"op", "of"} or not isinstance(der.get("of"), list) \
                    or any(not isinstance(x, str) for x in der["of"]):
                raise SpecError(f"{where}.derived must be {{op: ..., of: [metric, ...]}}")
            return cls(key=key, label="", aggregate="derived", derived={"op": der.get("op"), "of": list(der["of"])},
                       description=_text(f"{where}.description", d.get("description"), MAX_DESCRIPTION),
                       by=_text(f"{where}.by", d.get("by"), 200))
        extra = set(d) - {"label", "aggregate", "field", "filter_rule", "group_by", "via", "time_field",
                          "time_grain", "unit_field", "description", "by"}
        if extra:
            raise SpecError(f"{where}: unknown keys {sorted(extra)}")
        group = d.get("group_by") or []
        if not isinstance(group, list) or any(not isinstance(x, str) for x in group):
            raise SpecError(f"{where}.group_by must be a list of properties")
        via = d.get("via") or []
        if not isinstance(via, list) or any(not isinstance(x, str) for x in via):
            raise SpecError(f"{where}.via must be a list of edge labels")
        fr = d.get("filter_rule")
        if fr is not None and not isinstance(fr, str) and (not isinstance(fr, list) or not fr
                                                           or any(not isinstance(x, str) for x in fr)):
            raise SpecError(f"{where}.filter_rule must be a rule key or a list of rule keys")
        return cls(key=key, label=str(d.get("label") or ""), aggregate=str(d.get("aggregate") or ""),
                   field=d.get("field"), filter_rule=fr, group_by=list(group), via=list(via),
                   time_field=d.get("time_field"), time_grain=d.get("time_grain"), unit_field=d.get("unit_field"),
                   description=_text(f"{where}.description", d.get("description"), MAX_DESCRIPTION),
                   by=_text(f"{where}.by", d.get("by"), 200))


def _scalar(v: Any) -> bool:
    return isinstance(v, (str, int, float, bool))


def _word(name: str, flags: int = 0) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", flags)


def mentioned_labels(text: str, spec: Spec) -> set[str]:
    """Labels whose name (exact case) or source table (any case) appears in text as a word.

    Label names match by case so that an edge called HAS is not found in "who has"; table names are
    usually lower case and written so in prose, so they match in any case.
    """
    vertex_tables = {l.table for l in spec.labels.values() if not l.is_edge}
    out = set()
    for l in spec.labels.values():
        # an edge's table names the edge only when no vertex reads it (a link table such as order_items)
        by_table = not l.is_edge or l.table not in vertex_tables
        if _word(l.name).search(text) or (by_table and _word(l.table, re.IGNORECASE).search(text)):
            out.add(l.name)
    return out


def meaning_may_name(l: Label) -> set[str]:
    """Labels a label's meaning may name: itself, and an edge's two ends, which its shape already shows."""
    return {l.name} | ({l.from_label, l.to_label} if l.is_edge else set())


@dataclass
class Label:
    name: str
    kind: str  # vertex | edge
    table: str
    readers: list[str] = field(default_factory=list)
    properties: list[str] = field(default_factory=list)
    key: list[str] = field(default_factory=list)  # vertex only
    from_label: str | None = None  # edge only
    to_label: str | None = None
    from_columns: list[str] = field(default_factory=list)
    to_columns: list[str] = field(default_factory=list)
    to_key: list[str] = field(default_factory=list)  # parent columns to_columns match; default its key
    row_acl: RowAcl | None = None
    inferred: dict[str, Any] | None = None  # evidence for a relation that is not a declared FK
    renamed_from: str | None = None  # the label's earlier name: apply renames it in place, keeping its history
    valid_from: str | None = None  # source column with each row's change time; without it, versions start at the load
    meaning: Meaning | None = None

    @property
    def is_edge(self) -> bool:
        return self.kind == "edge"

    def to_dict(self) -> dict[str, Any]:
        src: dict[str, Any] = {"table": self.table}
        if self.is_edge:
            src.update(
                {
                    "from": self.from_label,
                    "to": self.to_label,
                    "from_columns": list(self.from_columns),
                    "to_columns": list(self.to_columns),
                }
            )
            if self.to_key:
                src["to_key"] = list(self.to_key)
        else:
            src["key"] = list(self.key)
        if self.valid_from:
            src["valid_from"] = self.valid_from
        d: dict[str, Any] = {"kind": self.kind, "source": src}
        if self.renamed_from:
            d["renamed_from"] = self.renamed_from
        if self.properties:
            d["properties"] = list(self.properties)
        d["readers"] = list(self.readers)
        if self.row_acl:
            if self.row_acl.from_edge:
                d["row_acl"] = {"from": self.row_acl.from_edge}
            else:
                d["row_acl"] = {"column": self.row_acl.column, "role": self.row_acl.role}
            if self.row_acl.if_missing != "deny":
                d["row_acl"]["if_missing"] = self.row_acl.if_missing
        if self.inferred:
            d["inferred"] = dict(self.inferred)
        if self.meaning and not self.meaning.is_empty():
            d["meaning"] = self.meaning.to_dict()
        return d


@dataclass
class Spec:
    graph: str
    version: int
    schema: str = "public"
    labels: dict[str, Label] = field(default_factory=dict)
    # more source schemas; a label reads one of them when its table is `schema.table` with that schema
    extra_schemas: list[str] = field(default_factory=list)
    approvers: list[str] = field(default_factory=list)
    min_approvals: int = 1
    vle_roles: list[str] = field(default_factory=list)
    naming: dict[str, Any] = field(default_factory=dict)  # conventions inference used; see infer.Naming
    exclude: list[str] = field(default_factory=list)  # sources re-drafts leave out: `table` or `table:col,col`
    store: str | None = None  # "age", "postgres", "neo4j" or "memgraph"; None: the graph's own, else AGE when installed
    terms: dict[str, Term] = field(default_factory=dict)
    rules: dict[str, Rule] = field(default_factory=dict)
    metrics: dict[str, Metric] = field(default_factory=dict)

    # ---- construction -------------------------------------------------
    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Spec:
        try:
            graph = d["graph"]
            version = int(d["version"])
        except (KeyError, TypeError, ValueError) as e:
            raise SpecError(f"spec needs 'graph' and integer 'version': {e}") from e
        gov = d.get("governance") or {}
        pol = d.get("policy") or {}
        spec = cls(
            graph=graph,
            version=version,
            schema=(d.get("source") or {}).get("schema", "public"),
            extra_schemas=(d.get("source") or {}).get("extra_schemas") or [],
            approvers=list(gov.get("approvers") or []),
            min_approvals=int(gov.get("min_approvals", 1)),
            vle_roles=list(pol.get("vle_roles") or []),
            naming=copy.deepcopy(d.get("naming") or {}),
            exclude=d.get("exclude") or [],
            store=d.get("store"),
        )
        for name, ld in (d.get("labels") or {}).items():
            spec.labels[name] = _label_from_dict(name, ld)
        terms = d.get("terms") or {}
        if not isinstance(terms, dict):
            raise SpecError("terms must map a term key to its definition")
        for key, td in terms.items():
            spec.terms[str(key)] = Term.from_dict(str(key), td)
        for section, cls_ in (("rules", Rule), ("metrics", Metric)):
            items = d.get(section) or {}
            if not isinstance(items, dict):
                raise SpecError(f"{section} must map a key to its definition")
            for key, item in items.items():
                getattr(spec, section)[str(key)] = cls_.from_dict(str(key), item)
        spec.validate()
        return spec

    @classmethod
    def load(cls, path: str | Path) -> Spec:
        return cls.from_dict(yaml.safe_load(Path(path).read_text(encoding="utf-8")))

    @classmethod
    def from_yaml(cls, text: str) -> Spec:
        return cls.from_dict(yaml.safe_load(text))

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "graph": self.graph,
            "version": self.version,
        }
        if self.store:  # left out when unset, so specs written before it keep their digest
            d["store"] = self.store
        d |= {
            # extra_schemas left out when empty, so specs written before it keep their digest
            "source": {"schema": self.schema} | ({"extra_schemas": list(self.extra_schemas)}
                                                  if self.extra_schemas else {}),
            "governance": {"approvers": list(self.approvers), "min_approvals": self.min_approvals},
            "policy": {"vle_roles": list(self.vle_roles)},
        }
        if self.naming:  # left out when empty, so specs written before it keep their digest
            d["naming"] = copy.deepcopy(self.naming)
        if self.exclude:  # likewise
            d["exclude"] = list(self.exclude)
        d["labels"] = {n: l.to_dict() for n, l in self.labels.items()}
        if self.terms:  # left out when empty, so specs written before it keep their digest
            d["terms"] = {k: t.to_dict() for k, t in self.terms.items()}
        if self.rules:  # likewise
            d["rules"] = {k: r.to_dict() for k, r in self.rules.items()}
        if self.metrics:  # likewise
            d["metrics"] = {k: m.to_dict() for k, m in self.metrics.items()}
        return d

    def to_yaml(self) -> str:
        return yaml.safe_dump(self.to_dict(), sort_keys=False, allow_unicode=True)

    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True).encode()).hexdigest()

    # ---- queries ------------------------------------------------------
    @property
    def schemas(self) -> list[str]:
        """Every source schema: the default one first."""
        return [self.schema, *self.extra_schemas]

    def source_of(self, table: str) -> tuple[str, str]:
        """(schema, table name) of a label's source table.

        ``table`` is the table name in the default schema, or ``schema.table`` for a schema in
        ``extra_schemas``. A dot before any other prefix is part of the name.
        """
        first, dot, rest = table.partition(".")
        if dot and first in self.extra_schemas:
            return first, rest
        return self.schema, table

    def qualified(self, table: str) -> str:
        """schema.table, for messages."""
        return ".".join(self.source_of(table))

    def vertices(self) -> list[Label]:
        return [l for l in self.labels.values() if not l.is_edge]

    def edges(self) -> list[Label]:
        return [l for l in self.labels.values() if l.is_edge]

    def all_roles(self) -> set[str]:
        roles: set[str] = set(self.vle_roles) | set(self.approvers)
        for l in self.labels.values():
            roles |= set(l.readers)
        return roles

    def _validate_bolt(self) -> None:
        """What the neo4j and memgraph stores cannot enforce or would confuse with their own names."""
        store = self.store or "neo4j"
        product = {"neo4j": "Neo4j", "memgraph": "Memgraph"}[store]
        if self.vle_roles:
            raise SpecError(f"policy.vle_roles applies to Apache AGE only: {product} enforces its privileges on "
                            "variable-length paths too; remove it")
        if "__" in self.graph or self.graph.endswith("_"):
            # go_<graph>__ must be a prefix of no other graph's names: shop_ with role sales and shop with
            # role _sales would both be go_shop___sales
            raise SpecError(f"graph name {self.graph!r}: the {store} store names its roles go_<graph>__<role>, "
                            "so a graph name may not contain __ or end in _")
        for name, l in self.labels.items():
            if "_json" in l.properties:
                raise SpecError(f"label {name}: the property name _json is reserved in the {store} store")
            if name.startswith("_") or name.endswith("__closed"):
                raise SpecError(f"label {name}: names starting with _ or ending in __closed are reserved "
                                f"in the {store} store")
            if store == "memgraph" and l.row_acl:
                # Memgraph's privileges name labels, edge types and properties, never a property's value
                raise SpecError(f"label {name}: a row ACL needs privileges on a property's value, which Memgraph "
                                "does not have; split the rows into labels with their own readers")
            if l.is_edge and l.row_acl:
                raise SpecError(f"edge {name}: a row ACL on an edge needs relationship property privileges, "
                                "which Neo4j 5.26 does not have; edges already hide with either end")
            if l.renamed_from and store != "neo4j":
                # a rename commits in the graph store before apply_log does; the neo4j store records it on
                # the graph's marker first, so a stopped apply is finished by the next one
                raise SpecError(f"label {name}: renamed_from is not available on the {store} store yet; "
                                "add the label under its new name instead")

    def validate(self) -> None:
        if not IDENT.match(self.graph) or len(self.graph) < 3:
            # AGE rejects very short graph names
            raise SpecError(f"graph name {self.graph!r} must be an identifier of 3+ characters")
        if self.min_approvals < 1:
            raise SpecError("governance.min_approvals must be >= 1")
        if self.store not in (None, "age", "postgres", "neo4j", "memgraph"):
            raise SpecError(f"store must be age, postgres, neo4j or memgraph, not {self.store!r}")
        if self.store in ("neo4j", "memgraph"):
            self._validate_bolt()
        if self.store == "postgres":
            if self.vle_roles:
                raise SpecError("policy.vle_roles applies to Apache AGE only: the postgres store has no "
                                "graph cache to trust a role with; remove it")
            for name in self.labels:
                if name.startswith("_"):
                    raise SpecError(f"label {name}: names starting with _ are reserved in the postgres store")
        if not isinstance(self.naming, dict) or any(
                k not in ("table_prefixes", "column_patterns", "aliases", "by") for k in self.naming):
            raise SpecError("naming may only hold table_prefixes, column_patterns, aliases and by")
        if not isinstance(self.naming.get("aliases") or {}, dict) or any(
                not isinstance(self.naming.get(k) or [], list) for k in ("table_prefixes", "column_patterns")):
            raise SpecError("naming: table_prefixes and column_patterns are lists, aliases is a mapping")
        if not isinstance(self.extra_schemas, list) or any(
                not isinstance(x, str) or not x for x in self.extra_schemas):
            raise SpecError("source.extra_schemas is a list of schema names")
        if len(set(self.schemas)) != len(self.schemas):
            raise SpecError("source.extra_schemas must not repeat a schema or source.schema")
        self.extra_schemas = list(self.extra_schemas)
        if not isinstance(self.exclude, list) or any(not isinstance(e, str) or not e.partition(":")[0]
                                                     for e in self.exclude):
            raise SpecError("exclude is a list of `table` or `table:column,column` strings")
        self.exclude = list(self.exclude)
        olds = [l.renamed_from for l in self.labels.values() if l.renamed_from]
        for l in self.labels.values():
            if not IDENT.match(l.name):
                raise SpecError(f"label {l.name!r} is not a plain identifier")
            if l.valid_from is not None and (not isinstance(l.valid_from, str) or not l.valid_from):
                raise SpecError(f"label {l.name}: source.valid_from must be a column name")
            if l.renamed_from is not None:
                if not isinstance(l.renamed_from, str) or not IDENT.match(l.renamed_from):
                    raise SpecError(f"label {l.name}: renamed_from must be a plain identifier")
                if l.renamed_from in self.labels:
                    raise SpecError(f"label {l.name}: renamed_from {l.renamed_from} is still a label of this spec")
                if olds.count(l.renamed_from) > 1:
                    raise SpecError(f"more than one label is renamed_from {l.renamed_from}")
            for r in l.readers:
                if not IDENT.match(r):
                    raise SpecError(f"reader role {r!r} on {l.name} is not a plain identifier")
            if l.is_edge:
                for end in (l.from_label, l.to_label):
                    if end not in self.labels or self.labels[end].is_edge:
                        raise SpecError(f"edge {l.name} refers to unknown vertex label {end!r}")
                if len(l.from_columns) != len(self.labels[l.from_label].key):
                    raise SpecError(f"edge {l.name}: from_columns must match key of {l.from_label}")
                target = l.to_key or self.labels[l.to_label].key
                if len(l.to_columns) != len(target):
                    raise SpecError(f"edge {l.name}: to_columns must match "
                                    f"{'to_key' if l.to_key else 'key'} of {l.to_label}")
            elif not l.key:
                raise SpecError(f"vertex {l.name} needs source.key")
            if l.row_acl and l.row_acl.from_edge:
                e = self.labels.get(l.row_acl.from_edge)
                if e is None or not e.is_edge:
                    raise SpecError(f"label {l.name}: row_acl.from {l.row_acl.from_edge!r} is not an edge label")
                if l.is_edge or e.from_label != l.name:
                    raise SpecError(f"label {l.name}: row_acl.from edge {e.name} must start at {l.name}")
                if e.table != l.table or list(e.from_columns) != list(l.key):
                    raise SpecError(f"label {l.name}: row_acl.from edge {e.name} must be a reference in {l.table} "
                                    "itself (one parent per row), not a link table")
                parent = self.labels[e.to_label]
                if not (parent.row_acl and parent.row_acl.column):
                    raise SpecError(f"label {l.name}: row_acl.from target {parent.name} has no row_acl column "
                                    "to inherit (one level only)")
        for l in self.labels.values():
            if l.meaning:
                unknown = sorted(set(l.meaning.properties) - set(l.properties))
                if unknown:
                    raise SpecError(f"label {l.name}: meaning.properties {unknown} is not a property of the label")
                other = sorted(mentioned_labels(l.meaning.text(), self) - meaning_may_name(l))
                if other:
                    # every reader of this label gets its meaning, readers of those labels or not
                    raise SpecError(f"label {l.name}: meaning mentions {other}, which its readers may not "
                                    "read; describe the label without naming them")
        for key, t in self.terms.items():
            if not IDENT.match(key):
                raise SpecError(f"term {key!r}: the key must be an identifier")
            if not t.name or not t.definition:
                raise SpecError(f"term {key}: name and definition are required")
            if not t.labels:
                raise SpecError(f"term {key}: needs at least one label in labels")
            for name in t.labels:
                if name not in self.labels:
                    raise SpecError(f"term {key}: unknown label {name}")
            missing = mentioned_labels(t.text(), self) - set(t.labels)
            if missing:
                # a role that cannot read those labels would still read their names in the term
                raise SpecError(f"term {key}: mentions {sorted(missing)} outside its labels; add them to labels")
        self._validate_definitions()

    def _validate_definitions(self) -> None:
        def on_label(where: str, label: str) -> Label:
            if label not in self.labels:
                raise SpecError(f"{where}: unknown label {label or '(none)'}")
            return self.labels[label]

        def prop(where: str, what: str, l: Label, name: str | None) -> None:
            if name is not None and name not in l.properties:
                raise SpecError(f"{where}: {what} {name} is not a property of {l.name}")

        def described(where: str, text: str | None, l: Label) -> None:
            other = sorted(mentioned_labels(text or "", self) - {l.name})
            if other:  # shown to readers of this label only
                raise SpecError(f"{where}: description mentions {other}; describe it without naming other labels")

        for key, r in self.rules.items():
            where = f"rule {key}"
            if not IDENT.match(key):
                raise SpecError(f"{where!r}: the key must be an identifier")
            l = on_label(where, r.label)
            if r.field is None and not r.all:
                raise SpecError(f"{where}: needs field and operator, or all")
            if r.field is not None:
                prop(where, "field", l, r.field)
                if r.operator not in OPERATORS:
                    raise SpecError(f"{where}: operator {r.operator} is not one of {', '.join(OPERATORS)}")
                if r.operator in ("is_null", "not_null"):
                    if r.value is not None:
                        raise SpecError(f"{where}: {r.operator} takes no value")
                elif r.operator in ("in", "not_in"):
                    if not isinstance(r.value, list) or not r.value or not all(_scalar(v) for v in r.value):
                        raise SpecError(f"{where}: {r.operator} needs a non-empty list of values")
                elif r.value is None:
                    raise SpecError(f"{where}: {r.operator} needs a value")
                elif r.operator in ("lt", "le", "gt", "ge") and (isinstance(r.value, bool) or
                                                                 not isinstance(r.value, (int, float, str))):
                    raise SpecError(f"{where}: {r.operator} compares with a number, text or date")
                elif not _scalar(r.value):
                    raise SpecError(f"{where}: value must be a number, text or boolean")
            for other in r.all:
                if other not in self.rules:
                    raise SpecError(f"{where}: unknown rule {other}")
                if self.rules[other].label != r.label:
                    raise SpecError(f"{where}: rule {other} is on {self.rules[other].label}, not {r.label}")
            described(where, r.description, l)
        for key in self.rules:  # rules that include themselves, directly or not
            stack, seen = list(self.rules[key].all), set()
            while stack:
                k = stack.pop()
                if k == key:
                    raise SpecError(f"rule {key}: its all list leads back to itself (a cycle)")
                if k not in seen:
                    seen.add(k)
                    stack.extend(self.rules[k].all)
        for key, m in self.metrics.items():
            where = f"metric {key}"
            if not IDENT.match(key):
                raise SpecError(f"{where!r}: the key must be an identifier")
            if m.derived is not None:
                self._validate_derived(where, m)
                continue
            l = on_label(where, m.label)
            if m.aggregate not in AGGREGATES:
                raise SpecError(f"{where}: aggregate {m.aggregate} is not one of {', '.join(AGGREGATES)}")
            if m.aggregate != "count" and m.field is None:
                raise SpecError(f"{where}: {m.aggregate} needs a field")
            prop(where, "field", l, m.field)
            path = self.metric_path(m)
            on_path = {m.label} | {step[2] for step in path}
            for g in m.group_by:
                if "." in g:
                    other, _, name = g.partition(".")
                    if other not in on_path:
                        raise SpecError(f"{where}: group_by {g}: {other} is not on its path")
                    prop(where, "group_by", self.labels[other], name)
                else:
                    prop(where, "group_by", l, g)
            prop(where, "time_field", l, m.time_field)
            prop(where, "unit_field", l, m.unit_field)
            if m.time_grain is not None:
                if m.time_grain not in TIME_GRAINS:
                    raise SpecError(f"{where}: time_grain {m.time_grain} is not one of {', '.join(TIME_GRAINS)}")
                if m.time_field is None:
                    raise SpecError(f"{where}: time_grain needs a time_field")
                if "period" in m.group_by:
                    raise SpecError(f"{where}: with time_grain, the group key period is taken; "
                                    "group by another property")
            if m.unit_field and m.aggregate in ("sum", "avg", "min", "max") and m.unit_field not in m.group_by:
                raise SpecError(f"{where}: unit_field {m.unit_field} must be in group_by, so values in "
                                "different units are never combined")
            for k in m.filter_rules:
                if k not in self.rules:
                    raise SpecError(f"{where}: unknown rule {k}")
                if self.rules[k].label not in on_path:
                    raise SpecError(f"{where}: rule {k} is on {self.rules[k].label}, which is not on the path "
                                    f"of {m.label}; add the edges to reach it to via")
            other = sorted(mentioned_labels(m.description or "", self) - on_path - set(m.via))
            if other:  # shown to readers of every label on the path only
                raise SpecError(f"{where}: description mentions {other}; describe it without naming other labels")

    def _validate_derived(self, where: str, m: Metric) -> None:
        op, of = m.derived["op"], m.derived["of"]
        if op not in DERIVED_OPS:
            raise SpecError(f"{where}: op {op} is not one of {', '.join(DERIVED_OPS)}")
        if len(of) != DERIVED_OPS[op]:
            raise SpecError(f"{where}: {op} takes {'two metrics' if DERIVED_OPS[op] == 2 else 'one metric'}")
        inputs = []
        for k in of:
            if k not in self.metrics:
                raise SpecError(f"{where}: unknown metric {k}")
            if self.metrics[k].derived is not None:
                raise SpecError(f"{where}: {k} is derived itself; derive from metrics with a label")
            inputs.append(self.metrics[k])
        if op in ("change", "growth") and inputs[0].time_grain is None:
            raise SpecError(f"{where}: {op} needs a metric with time_grain, to compare with the period before")
        if len(inputs) == 2:
            a, b = inputs
            if (a.group_by, a.time_grain) != (b.group_by, b.time_grain):
                raise SpecError(f"{where}: {a.key} and {b.key} must group the same way (group_by and time_grain)")
            if a.unit_field != b.unit_field:
                raise SpecError(f"{where}: {a.key} and {b.key} have different unit_field, so their values "
                                "may be in different units")
        named = sorted(mentioned_labels(m.description or "", self) - {i.label for i in inputs})
        if named:
            raise SpecError(f"{where}: description mentions {named}; describe it without naming other labels")

    def metric_path(self, m: Metric) -> list[tuple[str, str, str, bool]]:
        """(edge, from label, reached label, forward) for each edge in m.via, refusing what does not fit."""
        where, here, seen, out = f"metric {m.key}", m.label, {m.label}, []
        if len(m.via) > MAX_VIA:
            raise SpecError(f"{where}: via follows at most {MAX_VIA} edges")
        for e in m.via:
            el = self.labels.get(e)
            if el is None or not el.is_edge:
                raise SpecError(f"{where}: via {e} is not an edge label")
            if el.from_label == here:
                step = (e, here, el.to_label, True)
            elif el.to_label == here:
                step = (e, here, el.from_label, False)
            else:
                raise SpecError(f"{where}: via {e} joins {el.from_label} and {el.to_label}, not {here}")
            if step[2] in seen:
                raise SpecError(f"{where}: via reaches {step[2]} twice; a path visits each label once")
            seen.add(step[2])
            out.append(step)
            here = step[2]
        return out


def _label_from_dict(name: str, d: dict[str, Any]) -> Label:
    kind = d.get("kind", "vertex")
    if kind not in ("vertex", "edge"):
        raise SpecError(f"label {name}: kind must be vertex or edge")
    src = d.get("source") or {}
    if "table" not in src:
        raise SpecError(f"label {name}: source.table is required")
    acl = d.get("row_acl")
    row_acl = None
    if acl:
        if acl.get("if_missing", "deny") not in ("deny", "readers"):
            raise SpecError(f"label {name}: row_acl.if_missing must be deny or readers")
        if "from" in acl:
            if "column" in acl or "role" in acl:
                raise SpecError(f"label {name}: row_acl takes either column or from, not both")
            row_acl = RowAcl(from_edge=acl["from"], if_missing=acl.get("if_missing", "deny"))
        else:
            if "{value}" not in (acl.get("role") or ""):
                raise SpecError(f"label {name}: row_acl.role must contain {{value}}")
            row_acl = RowAcl(column=acl["column"], role=acl["role"], if_missing=acl.get("if_missing", "deny"))
    return Label(
        name=name,
        kind=kind,
        table=src["table"],
        readers=list(d.get("readers") or []),
        properties=list(d.get("properties") or []),
        key=list(src.get("key") or []),
        from_label=src.get("from"),
        to_label=src.get("to"),
        from_columns=list(src.get("from_columns") or []),
        to_columns=list(src.get("to_columns") or []),
        to_key=list(src.get("to_key") or []),
        row_acl=row_acl,
        inferred=dict(d["inferred"]) if d.get("inferred") else None,
        renamed_from=d.get("renamed_from") or None,
        valid_from=src.get("valid_from") or None,
        meaning=Meaning.from_dict(f"label {name}", d["meaning"]) if d.get("meaning") is not None else None,
    )


# ---- diff -------------------------------------------------------------
@dataclass
class Change:
    kind: str  # added | removed | changed
    label: str
    detail: str
    widens_access: bool = False
    inferred: bool = False

    def __str__(self) -> str:
        flag = "  [ACCESS WIDENED]" if self.widens_access else ""
        flag += "  [INFERRED]" if self.inferred else ""
        return f"{self.kind:8} {self.label}: {self.detail}{flag}"


def renames(spec: Spec) -> dict[str, str]:
    """Earlier label name -> its name in spec, for the labels spec renames."""
    return {l.renamed_from: n for n, l in spec.labels.items() if l.renamed_from}


def _ends_in(l: Label, names: dict[str, str]) -> str:
    """The endpoints of l with its end labels' names translated by names."""
    if l.kind != "edge" or not names:
        return _ends(l)
    c = copy.copy(l)
    c.from_label, c.to_label = names.get(l.from_label, l.from_label), names.get(l.to_label, l.to_label)
    return _ends(c)


def label_identity_changes(old: Spec, a: Label, new: Spec, b: Label) -> list[str]:
    """How label b of new means something other than label a of old: source, kind, key, endpoints.

    End labels new renames count as the same labels.
    """
    what = []
    if a.kind != b.kind:
        what.append(f"kind {a.kind} -> {b.kind}")
    if old.source_of(a.table) != new.source_of(b.table):
        what.append(f"source {old.qualified(a.table)} -> {new.qualified(b.table)}")
    if not a.is_edge and not b.is_edge and list(a.key) != list(b.key):
        what.append(f"key {list(a.key)} -> {list(b.key)}")
    if a.is_edge and b.is_edge and _ends_in(a, renames(new)) != _ends(b):
        what.append(f"endpoints {_ends(a)} -> {_ends(b)}")
    return what


def identity_changes(old: Spec, new: Spec) -> dict[str, list[str]]:
    """Labels a new version keeps by name but points at another source or relationship.

    Rows already in such a label were loaded under the old meaning; applying the new
    version would show them, and the new readers, under the new one.
    """
    out: dict[str, list[str]] = {}
    for name, b in sorted(new.labels.items()):
        src = b.renamed_from if b.renamed_from in old.labels else name
        if src in old.labels:
            what = label_identity_changes(old, old.labels[src], new, b)
            if what:
                out[name] = what
    return out


def diff(old: Spec, new: Spec) -> list[Change]:
    """Changes from old to new. Additions of readers or removal of row ACLs widen access."""
    out: list[Change] = []
    moved = {o: n for o, n in renames(new).items() if o in old.labels and n not in old.labels}
    for name in sorted(set(old.labels) | set(new.labels)):
        if name in moved:
            continue  # reported under its new name
        a, b = old.labels.get(name), new.labels.get(name)
        if a is None and b.renamed_from in moved:
            a = old.labels[b.renamed_from]
            out.append(Change("renamed", name, f"from {b.renamed_from}, history kept"))
        if a is None:
            detail = f"{b.kind} from {b.table}, readers={b.readers}"
            if b.kind == "edge":
                detail += f", {_ends(b)}"
            if b.inferred:
                detail += f", evidence={_evidence_str(b.inferred)}"
            out.append(Change("added", name, detail, bool(b.readers), inferred=bool(b.inferred)))
            continue
        if b is None:
            out.append(Change("removed", name, f"{a.kind} from {a.table}"))
            continue
        if a.kind != b.kind or a.table != b.table:
            out.append(Change("changed", name, f"source {a.kind}:{a.table} -> {b.kind}:{b.table}"))
        if not a.is_edge and not b.is_edge and list(a.key) != list(b.key):
            out.append(Change("changed", name, f"key {list(a.key)} -> {list(b.key)}"))
        ends_a, ends_b = _ends_in(a, moved), _ends(b)
        if ends_a != ends_b:
            out.append(Change("changed", name, f"endpoints {ends_a} -> {ends_b}", inferred=bool(b.inferred)))
        if a.inferred != b.inferred:
            ev = _evidence_str(b.inferred) if b.inferred else "none"
            out.append(Change("changed", name, f"evidence -> {ev}", inferred=bool(b.inferred)))
        if a.valid_from != b.valid_from:  # when versions start, not who sees what
            out.append(Change("changed", name, f"valid_from {a.valid_from or 'load time'} -> {b.valid_from or 'load time'}"))
        added_p, removed_p = set(b.properties) - set(a.properties), set(a.properties) - set(b.properties)
        if added_p or removed_p:
            out.append(
                Change("changed", name, f"properties +{sorted(added_p)} -{sorted(removed_p)}", bool(added_p))
            )
        added_r, removed_r = set(b.readers) - set(a.readers), set(a.readers) - set(b.readers)
        if added_r or removed_r:
            out.append(
                Change("changed", name, f"readers +{sorted(added_r)} -{sorted(removed_r)}", bool(added_r))
            )
        if (a.row_acl is None) != (b.row_acl is None) or (
            a.row_acl and b.row_acl and (a.row_acl.column, a.row_acl.role, a.row_acl.if_missing, a.row_acl.from_edge)
            != (b.row_acl.column, b.row_acl.role, b.row_acl.if_missing, b.row_acl.from_edge)
        ):
            widened = (a.row_acl is not None and b.row_acl is None) or bool(
                a.row_acl and b.row_acl and (
                    (a.row_acl.if_missing == "deny" and b.row_acl.if_missing == "readers")
                    # whose roles decide changes: the rows may open to other roles
                    or a.row_acl.from_edge != b.row_acl.from_edge))
            out.append(Change("changed", name, f"row_acl {_acl_str(a)} -> {_acl_str(b)}", widened))
        slots = _meaning_changes(a.meaning, b.meaning)
        if slots:  # what labels mean, not who sees what
            out.append(Change("changed", name, f"meaning: {', '.join(slots)}"))
    added_v = set(new.vle_roles) - set(old.vle_roles)
    if set(new.vle_roles) != set(old.vle_roles):
        out.append(Change("changed", "(policy)", f"vle_roles {old.vle_roles} -> {new.vle_roles}", bool(added_v)))
    if set(old.exclude) != set(new.exclude):  # what re-drafts leave out, not who sees what
        out.append(Change("changed", "(exclude)", f"{sorted(old.exclude)} -> {sorted(new.exclude)}"))
    if old.schemas != new.schemas:  # where labels read from; each label's own change is listed above
        out.append(Change("changed", "(source)", f"schemas {old.schemas} -> {new.schemas}"))
    if old.naming != new.naming:  # changes which candidates inference makes, not who sees what
        out.append(Change("changed", "(naming)", f"{_naming_str(old.naming)} -> {_naming_str(new.naming)}"))
    for key in sorted(set(old.terms) | set(new.terms)):
        a_t, b_t = old.terms.get(key), new.terms.get(key)
        where = f"term {key}"
        if a_t is None:
            out.append(Change("added", where, f"labels={b_t.labels}"))
        elif b_t is None:
            out.append(Change("removed", where, f"labels={a_t.labels}"))
        else:
            was = {moved.get(n, n) for n in a_t.labels}  # a renamed label is the same label
            if was != set(b_t.labels):
                # a term is shown to roles that can read all its labels: fewer labels, more roles
                out.append(Change("changed", where, f"labels {a_t.labels} -> {b_t.labels}",
                                  bool(was - set(b_t.labels))))
            text = [f for f in ("name", "definition", "expr", "synonyms") if getattr(a_t, f) != getattr(b_t, f)]
            if text:
                out.append(Change("changed", where, ", ".join(text)))
    for kind, a_all, b_all in (("rule", old.rules, new.rules), ("metric", old.metrics, new.metrics)):
        for key in sorted(set(a_all) | set(b_all)):
            a_d, b_d = a_all.get(key), b_all.get(key)
            where = f"{kind} {key}"
            if a_d is None:
                out.append(Change("added", where, f"on {b_d.label}"))
            elif b_d is None:
                out.append(Change("removed", where, f"on {a_d.label}"))
            else:
                da, db_ = a_d.to_dict(), b_d.to_dict()
                fields = sorted(k for k in set(da) | set(db_) if k != "by" and da.get(k) != db_.get(k))
                if fields:
                    # shown to readers of its label: another label can mean other readers
                    out.append(Change("changed", where, ", ".join(fields), moved.get(a_d.label, a_d.label) != b_d.label))
    return out


def _meaning_changes(a: Meaning | None, b: Meaning | None) -> list[str]:
    a, b = a or Meaning(), b or Meaning()
    out = [f for f in ("description", "synonyms") if getattr(a, f) != getattr(b, f)]
    props = sorted(p for p in set(a.properties) | set(b.properties) if a.properties.get(p) != b.properties.get(p))
    if props:
        out.append(f"properties[{', '.join(props)}]")
    return out


def _naming_str(n: dict[str, Any]) -> str:
    if not n:
        return "none"
    parts = [f"patterns={n.get('column_patterns') or []}"]
    if n.get("table_prefixes"):
        parts.append(f"prefixes={n['table_prefixes']}")
    if n.get("aliases"):
        parts.append(f"aliases={len(n['aliases'])}")
    if n.get("by"):
        parts.append(f"by={n['by']}")
    return ", ".join(parts)


def _evidence_str(ev: dict[str, Any]) -> str:
    if ev.get("junction"):  # a key-less table: evidence for each of its two references
        return f"junction (from: {_evidence_str(ev.get('from') or {})}; to: {_evidence_str(ev.get('to') or {})})"
    keys = ("method", "inclusion", "values_checked", "judge", "confidence", "reason")
    return ", ".join(f"{k}={ev[k]}" for k in keys if k in ev)


def _ends(l: Label) -> str:
    if l.kind != "edge":
        return ""
    to = f"{l.to_label}.{list(l.to_key)}" if l.to_key else l.to_label
    return f"{l.from_label}{list(l.from_columns)} -> {to}{list(l.to_columns)}"


def _acl_str(l: Label) -> str:
    if not l.row_acl:
        return "none"
    if l.row_acl.from_edge:
        return f"from {l.row_acl.from_edge} (if missing: {l.row_acl.if_missing})"
    return f"{l.row_acl.column}->{l.row_acl.role} (if missing: {l.row_acl.if_missing})"
