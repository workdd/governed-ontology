"""governed-ontology command line."""

from __future__ import annotations

import copy
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import click
import psycopg
from psycopg import sql as pgsql

from . import backend, carry, db, failures, governance, introspect
from . import infer as infer_mod
from . import instants as instants_mod
from . import source as source_mod
from .judge import DEFAULT_MODEL as CLAUDE_MODEL
from .spec import IDENT, Spec, SpecError, label_identity_changes
from .spec import diff as spec_diff

DSN = click.option("--dsn", envvar="ONTOLOGY_DSN", required=True, help="Graph database (env ONTOLOGY_DSN).")


def _ts(value: str | None) -> datetime | None:
    if value is None:
        return None
    t = datetime.fromisoformat(value)
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def apply_spec(conn, spec: Spec, indexes: bool = False) -> int:
    """Create the graph and labels and apply the access policy for a spec.

    With indexes, also index the id columns the policy looks up; returns how many were created.
    """
    return backend.for_spec(conn, spec).apply(spec, indexes=indexes)


def _relabeled(conn, spec: Spec) -> dict[str, list[str]]:
    """Labels spec keeps by name for another relationship while they already hold rows.

    Each label is compared with the newest applied version that defined it, so a label
    retired by an earlier version and brought back with another meaning is caught too.
    Raises GovernanceError or psycopg.Error when the applied versions cannot be read:
    an unchecked spec must not pass as one without conflicts.
    """
    versions = [v for (v,) in conn.execute(
        "SELECT DISTINCT version FROM governed_ontology.apply_log WHERE graph = %s ORDER BY version DESC",
        (spec.graph,)).fetchall()] if conn.execute("SELECT to_regclass('governed_ontology.apply_log')").fetchone()[0] else []
    seen: dict[str, tuple[Spec, object]] = {}
    for v in versions:
        old = governance.get_spec(conn, spec.graph, v)
        for name, label in old.labels.items():
            seen.setdefault(name, (old, label))
    changes, src = {}, {}
    for name, label in spec.labels.items():
        # a renamed label is compared with the label it renames, whose rows it takes over
        old_name = name if name in seen else label.renamed_from if label.renamed_from in seen else None
        if old_name:
            what = label_identity_changes(seen[old_name][0], seen[old_name][1], spec, label)
            if what:
                changes[name], src[name] = what, old_name
    loaded = backend.for_spec(conn, spec).labels_with_rows(spec.graph, list(src.values())) if changes else set()
    return {name: what for name, what in changes.items() if src[name] in loaded}


def _relabel_message(spec: Spec, bad: dict[str, list[str]]) -> str:
    lines = [f"{spec.graph} v{spec.version} keeps these label names for a different relationship, "
             "and the labels already hold rows loaded under the old one:"]
    lines += [f"  {name}: {'; '.join(what)}" for name, what in bad.items()]
    lines.append("Give the new relationship a new label name: the old label is then retired and keeps its history.")
    return "\n".join(lines)


def _no_llm_backend(ctx, param, value: str | None) -> None:
    if value not in (None, "", "sdk"):  # sdk was the default, and is what happens anyway
        raise click.UsageError(
            f"--llm-backend {value} (GOVERNED_ONTOLOGY_LLM_BACKEND) was removed in 0.19.0: governed-ontology no longer runs the "
            "claude CLI. Set ONTOLOGY_LLM_ENDPOINT and ONTOLOGY_LLM_MODEL to use any OpenAI-compatible endpoint, or build the "
            "graph without a model and let your own Claude Code propose the descriptions over MCP: "
            "governed-ontology mcp --graph GRAPH --allow-propose")


def _llm_options(f):
    """The model that drafts text: --llm-endpoint when set, else Claude, else none."""
    for o in reversed((
        click.option("--llm-endpoint", envvar="ONTOLOGY_LLM_ENDPOINT", metavar="URL",
                     help="An OpenAI-compatible API to use instead of Claude, hosted or one you run (vLLM, Ollama), such "
                          "as http://localhost:11434/v1. Name its model with --llm-model."),
        click.option("--llm-api-key", envvar="ONTOLOGY_LLM_API_KEY", metavar="KEY",
                     help="Key for --llm-endpoint, if it needs one. Prefer the variable: other users of this machine "
                          "can see command lines."),
        click.option("--llm-model", envvar="ONTOLOGY_LLM_MODEL", help=f"Default for Claude: {CLAUDE_MODEL}."),
        # gone in 0.19.0; still read, so that a script or a variable that asks for it is told what to use instead
        click.option("--llm-backend", envvar="GOVERNED_ONTOLOGY_LLM_BACKEND", hidden=True, expose_value=False,
                     is_eager=True, callback=_no_llm_backend),
        click.option("--llm-describe/--no-llm-describe", default=True, show_default=True,
                     help="Draft what labels, properties and business terms mean, from column comments first, then with "
                          "the LLM. With no LLM configured only the comments are used. With --from-spec only empty "
                          "slots are filled. --no-llm-describe skips it."),
    )):
        f = o(f)
    return f


class _Main(click.Group):
    """Prints an error the user can fix as one line, unless --debug asks for the traceback."""

    def invoke(self, ctx: click.Context):
        try:
            return super().invoke(ctx)
        except Exception as e:
            line = None if ctx.params.get("debug") else failures.explain(e)
            if line is None:
                raise
            raise click.ClickException(line) from e


@click.group(cls=_Main)
@click.version_option(package_name="governed-ontology")
@click.option("--debug", is_flag=True, envvar="GOVERNED_ONTOLOGY_DEBUG",
              help="Show the Python traceback of an error. Goes before the command: governed-ontology --debug load ...")
def main(debug: bool) -> None:
    """Build governed ontology graphs, on Apache AGE or plain PostgreSQL, with inherited permissions
    and point-in-time history."""


@main.command()
@click.option("--source", envvar="ONTOLOGY_SOURCE_DSN", required=True,
              help="Source database: a PostgreSQL DSN, or mysql://user:password@host:3306/database for MariaDB or MySQL.")
@click.option("--schema", "schemas", multiple=True, default=["public"], show_default=True,
              help="Source schema (on MariaDB or MySQL, a database; default: the DSN's). Repeat it, or list several "
                   "with commas, to read more than one: the first is the default, and tables in the others are read "
                   "as schema.table.")
@click.option("--graph", required=True)
@click.option("-o", "--output", type=click.Path(dir_okay=False), help="Write the spec here instead of stdout.")
@click.option("--infer", is_flag=True, help="Look for relations not declared as foreign keys. Name candidates need --naming or "
                   "--llm-naming, value-only ones --llm.")
@click.option("--threshold", default=0.95, show_default=True, help="Share of values that must exist in the target key.")
@click.option("--min-distinct", default=3, show_default=True, help="Distinct values needed for a name-less candidate.")
@click.option("--sample", default=10000, show_default=True, help="Distinct values checked per candidate.")
@click.option("--llm", is_flag=True, help="Optional: ask Claude about candidates whose names do not match, one call each "
                   "(needs the llm extra). On BIRD it found nothing --llm-naming missed.")
@click.option("--llm-propose", is_flag=True,
              help="Let Claude propose relations from the schema, including to unique and composite keys; "
                   "every proposal is checked against the data (needs the llm extra).")
@click.option("--naming", "naming_file", type=click.Path(exists=True, dir_okay=False),
              help="Naming conventions for name candidates: a YAML file with a `naming` section, such as an "
                   "earlier spec. Without --naming or --llm-naming there are no name candidates.")
@click.option("--llm-naming", is_flag=True, help="Let Claude read the schema's naming conventions, once per schema.")
@_llm_options
@click.option("--llm-samples", is_flag=True, help="Also send up to 5 example values per candidate to the LLM.")
@click.option("--vector", "vector_on", is_flag=True,
              help="Also accept value-only candidates by local vector similarity (no LLM). Off by default.")
@click.option("--vector-model", default="hash", show_default=True,
              help="hash (built in), st:<sentence-transformers model or path>, or http(s)://host/v1/embeddings[#model] "
                   "(a server you run; values are sent to it).")
@click.option("--vector-min-z", default=0.0, show_default=True,
              help="A vector pair must be this many standard deviations above the mean similarity of all pairs.")
@click.option("--vector-min-distinct", default=1, show_default=True, help="Distinct values a vector candidate needs.")
@click.option("--vector-max-density", default=0.5, show_default=True,
              help="Skip integer parent keys that fill at least this share of their range: anything small fits them.")
@click.option("--from-spec", "from_spec", type=click.Path(exists=True, dir_okay=False),
              help="A reviewed spec of the same source: keep its label names, directions, row ACLs, governance and "
                   "`exclude` list, matching labels by source table and columns. Never adds readers or properties.")
@click.option("--valid-from-column", "valid_from_column", metavar="COLUMN",
              help="Start each row's versions at this source column (such as updated_at) on every table that has it "
                   "as a date or timestamp; labels that already name one keep theirs.")
@click.option("--keys-from-data/--no-keys-from-data", default=True, show_default=True,
              help="A table that declares no key at all gets a primary key found in its rows (distinct, not null, "
                   "not blank in every row), marked in the spec as found in the data.")
@click.option("--strict", is_flag=True, help="With --from-spec: fail when the draft has a label the reviewed spec "
                                             "neither has nor excludes.")
def init(source: str, schemas: tuple[str, ...], graph: str, output: str | None, infer: bool, threshold: float,
         min_distinct: int, sample: int, llm: bool, llm_propose: bool, naming_file: str | None, llm_naming: bool,
         llm_endpoint: str | None, llm_api_key: str | None, llm_model: str | None,
         llm_samples: bool, from_spec: str | None, valid_from_column: str | None,
         strict: bool, llm_describe: bool, keys_from_data: bool = True, vector_on: bool = False,
         vector_model: str = "hash", vector_min_z: float = 0.0, vector_min_distinct: int = 1,
         vector_max_density: float = 0.5) -> None:
    """Draft an ontology spec from one or more source schemas and their grants."""
    if tuple(schemas) == ("public",) and source_mod.default_schema(source):
        schemas = (source_mod.default_schema(source),)  # a MariaDB database plays the part of the schema
    schemas_ = _schemas(schemas)
    schema = schemas_[0]
    if naming_file and llm_naming:
        raise click.UsageError("use --naming or --llm-naming, not both")
    if strict and not from_spec:
        raise click.UsageError("--strict needs --from-spec")
    if llm_endpoint and not llm_model:
        raise click.UsageError("name the endpoint's model with --llm-model or ONTOLOGY_LLM_MODEL")
    llm_model = llm_model or CLAUDE_MODEL
    describer_client = None
    if llm_describe:  # before the source is read, so a wrong setting fails at once
        from .judge import pick_client
        try:
            describer_client = pick_client(llm_endpoint, llm_api_key, llm_model)
        except RuntimeError as e:
            raise click.ClickException(f"{e}; or pass --no-llm-describe to draft without descriptions") from e
    reviewed = Spec.load(from_spec) if from_spec else None
    if reviewed is not None and reviewed.graph != graph:
        raise click.UsageError(f"{from_spec} is for graph {reviewed.graph}, not {graph}")
    with source_mod.connect(source) as conn:
        _check_schemas(conn, schemas_)
        tables = introspect.read_schemas(conn, schemas_)
        key_notes = introspect.keys_from_data(conn, tables, schema) if keys_from_data else []
        spec, warnings = introspect.draft_spec(tables, graph, schema, schemas_[1:])
        warnings[:0] = getattr(conn, "notes", []) + key_notes
        if infer or llm or llm_propose or naming_file or llm_naming or vector_on:
            from .judge import pick_client
            client = None  # each step then makes its own Claude client, and says so when it has no credentials
            if llm_endpoint and (llm or llm_propose or llm_naming):
                try:
                    client = pick_client(llm_endpoint, llm_api_key, llm_model)
                except RuntimeError as e:
                    raise click.ClickException(str(e)) from e
            naming = _naming(tables, naming_file, llm_naming, llm_model, client)
            if naming:
                spec.naming = naming.to_dict()
            judge = proposer = None
            if llm:
                from .judge import ClaudeJudge
                judge = ClaudeJudge(model=llm_model, client=client)
            if llm_propose:
                from .judge import ClaudeProposer
                proposer = ClaudeProposer(model=llm_model, client=client)
            opts = infer_mod.Options(threshold=threshold, min_distinct=min_distinct, sample=sample, naming=naming,
                                     judge=judge, proposer=proposer, send_samples=llm_samples,
                                     vector_min_z=vector_min_z, vector_min_distinct=vector_min_distinct,
                                     vector_max_density=vector_max_density)
            if vector_on:
                from .vector import make_embedder
                try:
                    opts.vector = make_embedder(vector_model)
                except (ValueError, RuntimeError) as e:
                    raise click.UsageError(str(e)) from e
            cands = infer_mod.infer(conn, schema, tables, opts)
            for e in opts.errors:
                click.echo(f"infer: {e}", err=True)
            added = infer_mod.add_to_spec(spec, tables, cands, warnings)
            for c in cands:
                if c.accepted or c.inclusion >= threshold:
                    click.echo(f"infer: {c}", err=True)
            unchecked = sum(1 for c in cands if c.reason == infer_mod.NOT_CHECKED)
            if unchecked:
                click.echo(f"infer: {unchecked} name-less candidate(s) not checked: only a judge (--llm) can accept "
                           "them", err=True)
            click.echo(f"infer: {len(added)} relation(s) added: {', '.join(added) or '-'}", err=True)
    if reviewed is not None:
        res = carry.carry_over(spec, reviewed, tables)
        spec = res.spec
        for n in res.notes:
            click.echo(f"from-spec: {n}", err=True)
        for what, items in (("dropped", res.dropped), ("excluded", res.excluded), ("new, review", res.new)):
            for i in items:
                click.echo(f"from-spec: {what}: {i}", err=True)
        click.echo(f"from-spec: v{spec.version}: {len(res.kept)} kept, {len(res.new)} new, "
                   f"{len(res.excluded)} excluded, {len(res.dropped)} dropped", err=True)
        if strict and res.new:
            raise click.ClickException(f"{len(res.new)} drafted label(s) are not in {from_spec}: "
                                       f"{', '.join(res.new)}. Add them, or list their source under `exclude`.")
    if valid_from_column:
        set_on = []
        for l in spec.labels.values():
            t = tables.get(l.table)
            typ = t.column_types.get(valid_from_column, ("", ""))[0] if t else ""
            if l.valid_from is None and typ.startswith(("date", "timestamp")):
                l.valid_from = valid_from_column
                set_on.append(l.name)
        click.echo(f"valid_from {valid_from_column}: {len(set_on)} label(s): {', '.join(set_on) or '-'}", err=True)
    if llm_describe:
        _describe(spec, tables, source, schema, llm_model, describer_client, llm_samples)
    for w in warnings:
        click.echo(f"warning: {w}", err=True)
    text = spec.to_yaml()
    if output:
        Path(output).write_text(text, encoding="utf-8")
        click.echo(f"wrote {output}: {len(spec.vertices())} vertex and {len(spec.edges())} edge labels", err=True)
    else:
        click.echo(text, nl=False)


def _schemas(given) -> list[str]:
    """--schema values, each possibly a comma-separated list, in order and without repeats."""
    out = [s.strip() for g in given for s in str(g).split(",") if s.strip()]
    if not out:
        raise click.UsageError("--schema needs a schema name")
    return list(dict.fromkeys(out))


def _check_schemas(conn, schemas: list[str]) -> None:
    """Stop at a schema with nothing to read, which is most often a misspelled one."""
    known = introspect.readable_schemas(conn, anything=True)
    if source_mod.is_mariadb(conn):  # whether case counts in a name depends on the server; its queries decide
        lower = {k.lower() for k in known}
        known = {s for s in schemas if s.lower() in lower}
    wrong = [s for s in schemas if s not in known]
    if wrong:
        there = introspect.readable_schemas(conn)
        raise click.ClickException(
            f"the source has no schema {', '.join(wrong)} with tables this login can read. "
            + (f"Schemas it can read: {', '.join(there)}" if there else "It can read no table in any schema: grant it "
               "USAGE on the schema and SELECT on the tables, or check the database name in the address"))


def _describe(spec: Spec, tables, source: str, schema: str, model: str, client, samples: bool) -> None:
    from .describe import ClaudeDescriber, NoDescriber, fill_meaning
    if client is None:
        click.echo("describe: no LLM is configured, so only column comments are used. Set ONTOLOGY_LLM_ENDPOINT or "
                   "ANTHROPIC_API_KEY to draft the rest, or let your agent do it over MCP.", err=True)
    try:
        describer = NoDescriber() if client is None else ClaudeDescriber(model=model, client=client)
        before = len(spec.terms)
        if samples:
            with source_mod.connect(source) as conn:
                notes = fill_meaning(spec, tables, describer, conn, schema, send_samples=True)
        else:
            notes = fill_meaning(spec, tables, describer)
    except (RuntimeError, SpecError) as e:
        raise click.ClickException(f"describe: {e}; nothing written") from e
    for n in notes:
        click.echo(n, err=True)
    described = sum(1 for l in spec.labels.values() if l.meaning and not l.meaning.is_empty())
    click.echo(f"describe: {described} of {len(spec.labels)} label(s) described, "
               f"{len(spec.terms) - before} term(s) added", err=True)


def _naming(tables, naming_file: str | None, llm_naming: bool, model: str, client=None) -> infer_mod.Naming:
    """Naming conventions from a file or from Claude, cleaned against the tables and reported."""
    if naming_file:
        import yaml
        data = yaml.safe_load(Path(naming_file).read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict) or not isinstance(data.get("naming"), dict):
            raise click.UsageError(f"{naming_file} has no `naming` section")
        n = data["naming"]
        if any(not isinstance(n.get(k) or [], list) for k in ("table_prefixes", "column_patterns")) \
                or not isinstance(n.get("aliases") or {}, dict):
            raise click.UsageError(f"{naming_file}: naming.table_prefixes and naming.column_patterns must be lists, "
                                   "naming.aliases a mapping")
        naming = infer_mod.Naming.from_dict(n)
        naming.by = naming.by or "file"
    elif llm_naming:
        from .judge import ClaudeNamer
        try:
            naming = ClaudeNamer(model=model, client=client).read(tables)
        except RuntimeError as e:
            click.echo(f"infer: naming not read ({e}); no name candidates", err=True)
            return infer_mod.Naming()
    else:
        click.echo("infer: no naming conventions, so no name candidates; use --llm-naming or --naming", err=True)
        return infer_mod.Naming()
    naming, dropped = naming.cleaned(tables)
    for d in dropped:
        click.echo(f"infer: naming: dropped {d}", err=True)
    click.echo(f"infer: naming ({naming.by}): patterns={naming.column_patterns} prefixes={naming.table_prefixes} "
               f"aliases={len(naming.aliases)}", err=True)
    return naming


@main.command()
@click.option("--source", envvar="ONTOLOGY_SOURCE_DSN", required=True)
@click.argument("spec_file", type=click.Path(exists=True, dir_okay=False))
def grants(source: str, spec_file: str) -> None:
    """Compare label readers with the source tables' SELECT grants."""
    spec = Spec.load(spec_file)
    with source_mod.connect(source) as conn:
        drift = introspect.readers_drift(spec, introspect.spec_tables(conn, spec))
        for n in getattr(conn, "notes", []):
            click.echo(f"warning: {n}", err=True)
    for line in drift:
        click.echo(line)
    if drift:
        sys.exit(1)
    click.echo("readers match the source grants")


@main.command()
@click.argument("old", type=click.Path(exists=True, dir_okay=False))
@click.argument("new", type=click.Path(exists=True, dir_okay=False))
def diff(old: str, new: str) -> None:
    """Show changes between two spec files; access widening is flagged."""
    changes = spec_diff(Spec.load(old), Spec.load(new))
    for c in changes:
        click.echo(str(c))
    if not changes:
        click.echo("no changes")


@main.group()
def ontology() -> None:
    """Propose, approve and inspect ontology versions."""


@ontology.command()
@DSN
def install(dsn: str) -> None:
    """Create the governance tables and triggers."""
    with db.connect(dsn) as conn:
        governance.install(conn)
    click.echo("installed")


@ontology.command()
@DSN
@click.argument("spec_file", type=click.Path(exists=True, dir_okay=False))
def propose(dsn: str, spec_file: str) -> None:
    """Submit a spec version for review."""
    spec = Spec.load(spec_file)
    with db.connect(dsn) as conn:
        try:
            prev = governance.applied_spec(conn, spec.graph)
        except governance.GovernanceError:
            prev = None
        governance.propose(conn, spec)
        try:  # advisory: the proposal is stored either way, and apply checks again as the owner
            relabeled, unchecked = _relabeled(conn, spec), None
        except (governance.GovernanceError, psycopg.Error) as e:
            relabeled, unchecked = {}, getattr(getattr(e, "diag", None), "message_primary", None) or str(e)
    click.echo(f"proposed {spec.graph} v{spec.version}")
    if relabeled:
        click.echo("warning: apply will refuse this version. " + _relabel_message(spec, relabeled), err=True)
    if unchecked:
        click.echo(f"note: could not check label meanings against the applied versions ({unchecked}); "
                   "apply checks them again", err=True)
    if prev is None:
        prev = Spec(graph=spec.graph, version=0, schema=spec.schema, extra_schemas=list(spec.extra_schemas))
    for c in spec_diff(prev, spec):
            click.echo(f"  {c}")


@ontology.command()
@DSN
@click.option("--graph", required=True)
@click.option("--version", "version", type=int, required=True)
@click.option("--comment")
def approve(dsn: str, graph: str, version: int, comment: str | None) -> None:
    """Approve a version as the connected role."""
    with db.connect(dsn) as conn:
        try:
            state = governance.approve(conn, graph, version, comment)
        except governance.GovernanceError as e:
            raise click.ClickException(str(e)) from e
    click.echo(f"{graph} v{version}: {state}")
    if state == "certified":
        click.echo(f"next: `governed-ontology apply --graph {graph}`, then "
                   f"`governed-ontology load --graph {graph} --source SOURCE_DSN`; "
                   "between the two, `status` calls the graph stale")


@ontology.command()
@DSN
@click.option("--graph", required=True)
@click.option("--version", type=int, help="Default: the applied version.")
@click.option("-o", "--output", type=click.Path(dir_okay=False), help="Write it here instead of stdout.")
def show(dsn: str, graph: str, version: int | None, output: str | None) -> None:
    """Print a version's spec, for example one an agent proposed; with -o, as the file to edit next."""
    with db.connect(dsn) as conn:
        try:
            spec = governance.get_spec(conn, graph, version) if version else governance.applied_spec(conn, graph)
        except governance.GovernanceError as e:
            raise click.ClickException(str(e)) from e
    if output:
        Path(output).write_text(spec.to_yaml(), encoding="utf-8")
        click.echo(f"wrote {output}: {graph} v{spec.version}", err=True)
    else:
        click.echo(spec.to_yaml(), nl=False)


@ontology.command()
@DSN
@click.option("--graph", required=True)
def status(dsn: str, graph: str) -> None:
    """List versions with approvals and apply time."""
    with db.connect(dsn) as conn:
        for v in governance.versions(conn, graph):
            applied = v["applied_at"].isoformat(timespec="seconds") if v["applied_at"] else "-"
            click.echo(
                f"v{v['version']:<4} {v['status']:<11} by {v['proposed_by']:<14} "
                f"approved by {','.join(v['approvers']) or '-':<20} applied {applied}"
            )


@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--indexes/--no-indexes", default=True, show_default=True,
              help="Index id, start_id and end_id of every label, which the access policy looks up. Without "
                   "them a reader's query scans every row the policy checks (bench/scale).")
@click.option("--reapply", is_flag=True,
              help="If the newest certified version is already applied, apply its policy again with this "
                   "release's SQL (after an upgrade); no new apply_log row.")
def apply(dsn: str, graph: str, indexes: bool, reapply: bool) -> None:
    """Apply the newest certified version: labels and access policy."""
    with db.connect(dsn) as conn, conn.transaction():
        # one transaction under a per-graph lock: the policy and its apply_log row commit together or not at all
        governance.lock(conn, graph)
        # also the load lock: a load that read the old version cannot write after this apply
        conn.execute("SELECT pg_advisory_xact_lock(hashtext('governed_ontology.load.' || %s))", (graph,))
        try:
            spec = governance.certified_to_apply(conn, graph)
        except governance.GovernanceError as e:
            # --indexes given on its own adds indexes to the applied version; the default does not
            asked = click.get_current_context().get_parameter_source("indexes") == click.core.ParameterSource.COMMANDLINE
            if not (((indexes and asked) or reapply) and "already applied" in str(e)):
                raise click.ClickException(str(e)) from e
            # nothing new to apply: the applied version again, no new apply_log row
            spec = governance.applied_spec(conn, graph)
            if reapply:
                made = apply_spec(conn, spec, indexes=indexes)
                click.echo(f"{graph} v{spec.version} applied again" + (f", {made} indexes created" if indexes else ""))
            else:
                made = backend.for_spec(conn, spec).ensure_indexes(spec)
                click.echo(f"{graph} v{spec.version} is already applied; {made} indexes created")
            return
        relabeled = _relabeled(conn, spec)
        if relabeled:
            raise click.ClickException(_relabel_message(spec, relabeled))
        try:
            made = apply_spec(conn, spec, indexes=indexes)
        except (ValueError, backend.BackendError) as e:
            raise click.ClickException(str(e)) from e
        governance.record_apply(conn, spec)
    click.echo(f"applied {graph} v{spec.version}" + (f", {made} indexes created" if indexes else ""))


@main.group(name="policy")
def policy_cmd() -> None:
    """Access policy SQL."""


@policy_cmd.command()
@click.argument("spec_file", type=click.Path(exists=True, dir_okay=False))
@click.option("--store", type=click.Choice(["age", "postgres", "neo4j", "memgraph"]),
              help="Graph store to render for. Default: the spec's store, else age.")
def render(spec_file: str, store: str | None) -> None:
    """Print the policy SQL for a spec without applying it."""
    click.echo(backend.render(Spec.load(spec_file), store), nl=False)


@main.command()
@DSN
@click.option("--source", envvar="ONTOLOGY_SOURCE_DSN", required=True,
              help="The relational source (env ONTOLOGY_SOURCE_DSN). The address of --dsn again when it is the same database.")
@click.option("--graph", required=True)
@click.option("--as-of", "as_of", help="Valid-time of this load (ISO 8601). Default: now, by the database clock.")
@click.option("--spec", "spec_file", type=click.Path(exists=True, dir_okay=False),
              help="Use this spec instead of the applied version (no governance).")
@click.option("--scheduled-by", "schedule", metavar="CRON",
              help='The schedule that starts this load, such as "0 2 * * *". Recorded with the run, so the dashboard and '
                   "load-history can tell the next run and a missed one. It does not schedule anything.")
@click.option("--time-zone", help="Time zone of --scheduled-by, such as Asia/Seoul. Default: UTC.")
@click.option("--max-age", metavar="DURATION",
              help="How old this graph's last load may get (30m, 6h, 1d, 2w) before the dashboard and load-history "
                   "show it as stale. Recorded with the run; `status` has its own --max-age.")
def load(dsn: str, source: str, graph: str, as_of: str | None, spec_file: str | None, schedule: str | None = None,
         time_zone: str | None = None, max_age: str | None = None) -> None:
    """Load source rows as a new point-in-time version of the graph.

    Every run, failed ones too, is recorded in governed_ontology.load_run: see `load-history`.
    """
    from . import runs
    if max_age:
        _max_age(max_age)
    with db.connect(dsn) as conn, runs.record(conn, dsn, graph, schedule, time_zone, max_age,
                                              warn=lambda text: click.echo(f"warning: {text}", err=True)) as run:
        with source_mod.connect(source) as src:
            if spec_file:
                spec = Spec.load(spec_file)
                if spec.graph != graph:
                    raise click.ClickException(f"spec is for graph {spec.graph}, not {graph}")
                version = None
            else:
                spec = governance.applied_spec(conn, graph)
                version = run.ontology_version = spec.version
            tables = introspect.spec_tables(src, spec)
            _check_source_schema(spec, tables)
            _follow_source_revokes(conn, tables, spec)
            try:
                stats = run.stats = backend.for_spec(conn, spec).load(src, spec, _ts(as_of), ontology_version=version)
            except backend.BackendError as e:
                raise click.ClickException(str(e)) from e
    for bucket, counts in stats.as_dict().items():
        if counts:
            click.echo(f"{bucket:15} " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))


def _max_age(text: str):
    from .status import parse_age
    try:
        return parse_age(text)
    except ValueError as e:
        raise click.BadParameter(str(e), param_hint="--max-age") from e


@main.command("load-history")
@DSN
@click.option("--graph", "names", multiple=True, help="Repeatable. Default: every graph whose loads this login may see.")
@click.option("--limit", type=click.IntRange(1, 1000), default=10, show_default=True, help="Runs per graph.")
@click.option("--failed", is_flag=True, help="Only the latest failed runs.")
@click.option("--max-age", metavar="DURATION", help="Stale after this, for graphs whose loads recorded no --max-age.")
@click.option("--json", "as_json", is_flag=True)
def load_history(dsn: str, names: tuple[str, ...], limit: int, failed: bool, max_age: str | None, as_json: bool) -> None:
    """Per graph: schedule, last success, next run, freshness, and the latest load runs. Reads only.

    Runs are shown to the owner of governed_ontology.load_run (the login that loads), superusers and the
    graph's approvers. For a check that fails when a graph is stale, use `status --max-age`.
    """
    import json

    from . import runs
    if max_age:
        _max_age(max_age)
    with db.connect(dsn) as conn:
        reports = [runs.report(conn, g, limit, max_age) for g in (names or runs.graphs(conn))]
    if as_json:
        click.echo(json.dumps(reports, default=str, indent=2))
        return
    if not reports:
        click.echo("no load runs that this login may see")
    for r in reports:
        click.echo(runs.render(r, failed))


def _at(conn, graph: str, value: str | None) -> datetime | None:
    """An ISO instant, or the one a tag of the graph names."""
    try:
        return instants_mod.at(conn, graph, value)
    except ValueError as e:
        raise click.ClickException(str(e)) from e


def _not_on_memgraph(conn, graph: str, what: str) -> None:
    if backend.for_connection(conn, graph).name == "memgraph":
        raise click.ClickException(f"{what} is not available on the memgraph store yet")


def _check_source_schema(spec: Spec, tables) -> None:
    """Stop before writing when the source lost a table or column the applied spec reads; note what is new."""
    gone, new = introspect.source_schema_changes(spec, tables)
    if gone:
        raise click.ClickException(
            "the source changed under the applied spec, nothing was loaded:\n  " + "\n  ".join(gone)
            + "\nRe-draft with `governed-ontology init --from-spec <reviewed spec>`, then propose, approve and apply.")
    for item in new:
        click.echo(f"note: {item} is not in the spec; add it with a new version, or list it under `exclude`",
                   err=True)


def _follow_source_revokes(conn, tables, spec: Spec) -> None:
    """Close the graph to readers that lost SELECT on a label's source table; never open it to new ones.

    Narrowing needs no approval: a reader the source no longer trusts should not keep reading its rows
    until the next version is certified. Widening does, so a new source reader is only reported.
    """
    from .sqltext import qi
    lost, gained = introspect.source_access_changes(spec, tables)
    store = backend.for_spec(conn, spec) if lost else None
    if store is not None and store.name in ("neo4j", "memgraph"):
        with conn.transaction():
            # under apply's lock, from the applied spec as it is now, not the one this load read
            # (or a --spec file): the privileges in Neo4j are written from the applied version only
            governance.lock(conn, spec.graph)
            applied = None
            if conn.execute("SELECT to_regclass('governed_ontology.apply_log')").fetchone()[0] and \
                    governance.applied_version(conn, spec.graph) is not None:
                applied = governance.applied_spec(conn, spec.graph)
            lost = introspect.source_access_changes(applied, tables)[0] \
                if applied is not None and applied.schemas == spec.schemas else {}
            if lost:
                narrowed = copy.deepcopy(applied)
                for name, roles in lost.items():
                    narrowed.labels[name].readers = [r for r in narrowed.labels[name].readers if r not in roles]
                backend.for_spec(conn, applied).grant(narrowed)
        for name, roles in sorted(lost.items()):  # labels of the applied spec, which --spec may lack
            click.echo(f"revoked {name} from {sorted(roles)} in {store.product}: they lost SELECT on "
                       f"{applied.qualified(applied.labels[name].table)} in the source. Propose a version without them "
                       "to record it.", err=True)
        lost = {}
    for name, roles in sorted(lost.items()):
        table = f"{qi(spec.graph)}.{qi(name)}"
        holding = [r for r in roles if conn.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = %s) AND has_table_privilege(%s, %s, 'SELECT')",
            (r, r, table)).fetchone()[0]]
        if not holding:
            continue
        for r in holding:
            conn.execute(f"REVOKE SELECT ON {table} FROM {qi(r)}")
        src_table = spec.qualified(spec.labels[name].table)
        click.echo(f"revoked SELECT on {name} from {holding}: it lost SELECT on {src_table} in the source. "
                   "Propose a version without them to record it.", err=True)
    for name, roles in sorted(gained.items()):
        src_table = spec.qualified(spec.labels[name].table)
        click.echo(f"note: {', '.join(roles)} can now read {src_table} but not {name}; "
                   "propose a version to add them", err=True)


@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--role", "roles", multiple=True, help="Role to probe. Default: every reader in the spec.")
@click.option("--as-of", "as_of", help="Check visibility at this time (ISO 8601). Default: now, by the database clock.")
@click.option("--spec", "spec_file", type=click.Path(exists=True, dir_okay=False))
def audit(dsn: str, graph: str, roles: tuple[str, ...], as_of: str | None, spec_file: str | None) -> None:
    """Query the graph as each role and report rows it should not see.

    A throwaway role with no grant is always probed too: it must see nothing.
    """
    with db.connect(dsn) as conn:
        spec = Spec.load(spec_file) if spec_file else governance.applied_spec(conn, graph)
        targets = list(roles) or sorted({r for l in spec.labels.values() for r in l.readers})
        store = backend.for_spec(conn, spec)
        at = _at(conn, graph, as_of)
        try:
            results = store.audit(spec, targets, at)
            results += store.audit_without_grants(spec, at)
            drift = store.grant_drift(spec)
        except backend.BackendError as e:
            raise click.ClickException(str(e)) from e
    for r in results:
        click.echo(str(r))
    for d in drift:
        click.echo(f"DRIFT {d}")
    leaks = [r for r in results if not r.ok]
    skipped = sum(r.skipped for r in results)
    click.echo(f"{len(leaks)} leaking probe(s) out of {len(results)}, {len(drift)} grant drift(s)"
               + (f", {skipped} skipped" if skipped else ""))
    if leaks or drift:
        sys.exit(2)


@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--as-of", "as_of", required=True)
@click.option("--target", required=True, help="Name of the new graph.")
@click.option("--spec", "spec_file", type=click.Path(exists=True, dir_okay=False))
def snapshot(dsn: str, graph: str, as_of: str, target: str, spec_file: str | None) -> None:
    """Copy the graph as of one instant into a new graph with the same policy."""
    with db.connect(dsn) as conn:
        spec = Spec.load(spec_file) if spec_file else governance.applied_spec(conn, graph)
        at = _at(conn, graph, as_of)
        near = instants_mod.thinned(conn, graph, at)
        if near is not None:  # a copy would pass for whole
            raise click.ClickException(instants_mod.warning(at.isoformat(), near))
        try:
            backend.for_spec(conn, spec).snapshot(spec, at, target)
        except backend.BackendError as e:
            raise click.ClickException(str(e)) from e
    click.echo(f"created {target} as of {as_of}")



def _check_can_build(conn, graph: str) -> None:
    """Before anything is written: on AGE, apply would fail after version 1 is already approved."""
    lacks = conn.execute(
        "SELECT NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AND EXISTS (SELECT 1 FROM pg_class c "
        "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'ag_catalog' AND c.relname = 'ag_graph' "
        "AND NOT (has_schema_privilege(n.oid, 'USAGE') AND has_table_privilege(c.oid, 'INSERT')))").fetchone()[0]
    if lacks:
        raise click.ClickException(f"{conn.info.user} cannot make the graph {graph}. {failures.AGE_NEEDS}")


def _install(conn) -> None:
    """governance.install, saying who can when this login may not."""
    try:
        governance.install(conn)
    except psycopg.errors.InsufficientPrivilege as e:
        me, database, owner = conn.execute(
            "SELECT current_user, current_database(), (SELECT pg_get_userbyid(nspowner) FROM pg_namespace "
            "WHERE nspname = 'governed_ontology')").fetchone()
        raise click.ClickException(
            f"{me} may not change the governed_ontology schema of this database, which belongs to {owner}: "
            f"connect as {owner} or as a superuser" if owner else
            f"{me} may not create the governed_ontology schema: connect as another login, or have the database's owner run "
            f'GRANT CREATE ON DATABASE "{database}" TO "{me}"') from e


def _reads(conn, spec: Spec) -> dict[str, int]:
    """How many labels each reader role may read, itself or through a role it belongs to; most first."""
    readers = sorted({r for l in spec.labels.values() for r in l.readers})
    acts = {(a, b) for a, b in conn.execute(
        "SELECT a.rolname::text, b.rolname::text FROM pg_roles a, pg_roles b WHERE a.rolname = ANY (%s) "
        "AND b.rolname = ANY (%s) AND pg_has_role(a.oid, b.oid, 'USAGE')", (readers, readers))}
    count = {r: sum(any(x == r or (r, x) in acts for x in l.readers) for l in spec.labels.values()) for r in readers}
    return dict(sorted(count.items(), key=lambda kv: (-kv[1], kv[0])))


def certify_first(dsn: str, spec: Spec, approver: str, on_step=lambda step: None) -> None:
    """Propose version 1 and approve it as an approver role, made here when it does not exist."""
    with db.connect(dsn) as conn:
        me = conn.execute("SELECT current_user").fetchone()[0]
        try:
            with conn.transaction():
                if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (approver,)).fetchone() is None:
                    conn.execute(pgsql.SQL("CREATE ROLE {} NOLOGIN").format(pgsql.Identifier(approver)))
                    conn.execute(pgsql.SQL("GRANT {} TO {}").format(
                        pgsql.Identifier(approver), pgsql.Identifier(me)))
                elif not conn.execute("SELECT pg_has_role(current_user, %s, 'SET')", (approver,)).fetchone()[0]:
                    raise click.ClickException(f"you ({me}) cannot act as {approver}: pass --approver with a role "
                                               "you are a member of")
        except psycopg.errors.InsufficientPrivilege as e:
            raise click.ClickException(f"cannot create role {approver} ({e.diag.message_primary}): "
                                       "pass --approver with a role you are a member of") from e
        on_step("propose")
        governance.propose(conn, spec)
        click.echo(f"proposed {spec.graph} v{spec.version} as {me}")
        on_step("approve")
        conn.execute(pgsql.SQL("SET ROLE {}").format(pgsql.Identifier(approver)))
        try:
            state = governance.approve(conn, spec.graph, spec.version, "quickstart")
        except governance.GovernanceError as e:
            raise click.ClickException(str(e)) from e
        finally:
            conn.execute("RESET ROLE")
        click.echo(f"approved {spec.graph} v{spec.version} as {approver}: {state}")


@main.command()
@DSN
@click.option("--source", envvar="ONTOLOGY_SOURCE_DSN", help="The relational source. Default: the --dsn database.")
@click.option("--schema", "schemas", multiple=True, required=True,
              help="Source schema to map; repeat it or use commas for more than one, as in init.")
@click.option("--graph", required=True, help="Name of the new graph.")
@click.option("--approver", help="Role that approves version 1; you must be a member. "
                                 "Default: GRAPH_approver, created and granted to you.")
@click.option("-o", "--output", type=click.Path(dir_okay=False), help="Where to write the spec. Default: GRAPH.yaml.")
@_llm_options
@click.pass_context
def quickstart(ctx: click.Context, dsn: str, source: str | None, schemas: tuple[str, ...], graph: str, approver: str | None,
               output: str | None, llm_describe: bool, llm_endpoint: str | None, llm_api_key: str | None,
               llm_model: str | None) -> None:
    """From a schema to a graph an agent can query, in one command: init, propose, approve, apply, load.

    For trying governed-ontology on your own data. Version 1 is approved by an approver role on your behalf;
    before other people rely on the graph, set governance.approvers to real reviewers and use
    `ontology propose` and `ontology approve` for the next version.
    """
    from .describe import missing
    source = source or dsn
    output = output or f"{graph}.yaml"
    approver = approver or f"{graph}_approver"
    if not IDENT.match(graph) or len(graph) < 3:
        raise click.ClickException(f"--graph {graph}: a graph name has 3 or more characters, only letters, digits and _, "
                                   "and starts with a letter or _")
    with source_mod.connect(source) as src:  # nothing is written before the source is known to be right
        _check_schemas(src, _schemas(schemas))
    with db.connect(dsn) as conn:
        _check_can_build(conn, graph)
        _install(conn)
        if governance.versions(conn, graph):
            raise click.ClickException(f"{graph} already has versions: use `ontology propose` and "
                                       "`ontology approve` for the next one, or pick another --graph")
    ctx.invoke(init, source=source, schemas=schemas, graph=graph, output=output, llm_describe=llm_describe,
               llm_endpoint=llm_endpoint, llm_api_key=llm_api_key, llm_model=llm_model)
    spec = Spec.load(output)
    if not spec.vertices():
        raise click.ClickException(f"no table in {', '.join(_schemas(schemas))} has a primary key this login can read, so "
                                   "there is nothing to make nodes from. Nothing was proposed")
    spec.approvers, spec.min_approvals = [approver], 1
    Path(output).write_text(spec.to_yaml(), encoding="utf-8")
    certify_first(dsn, spec, approver)
    ctx.invoke(apply, dsn=dsn, graph=graph)
    ctx.invoke(load, dsn=dsn, source=source, graph=graph)
    with db.connect(dsn) as conn:
        readers = _reads(conn, spec)
    if not readers:
        click.echo("no label has a reader: grant SELECT on the source tables to the roles that should see them, "
                   "then run quickstart again with another --graph", err=True)
        return
    # the reader of the most labels: an agent writes descriptions only for the labels its role reads
    reader, most, of = next(iter(readers)), max(readers.values()), len(spec.labels)
    rest = f". {reader} cannot read {of - most} of the {of}: connect once more with another role for those" if most < of else ""
    as_reader = _with_role(dsn, reader)
    undescribed = any(missing(l) for l in spec.labels.values())
    here = "" if os.environ.get("ONTOLOGY_DSN") == dsn else f" --dsn '{dsn}'"
    # always named, or an ONTOLOGY_SOURCE_DSN set later would win; a source elsewhere is not repeated, for its password
    from_ = f" --source '{dsn}'" if source == dsn else " --source SOURCE_DSN"
    click.echo(
        f"\n{graph} is ready. Readers, and how many of its {of} labels each may read: "
        f"{', '.join(f'{r} {n}' for r, n in readers.items())}.\n"
        f"Look at it in the browser, as each of them:\n\ngoverned-ontology start{here} --graph {graph}\n\n"
        f"Connect an agent as one of them; it sees only what that role may read. This is {reader}:\n\n"
        f"claude mcp add {graph} -e ONTOLOGY_DSN='{as_reader}' -- governed-ontology mcp --graph {graph}"
        + (" --allow-propose\n\n"
           f"In Claude Code, ask: fill in the descriptions for {graph}\n"
           "It can only propose them, and only for labels its role may read"
           f"{rest}. The answer names the commands that make them take effect.\n\n" if undescribed else "\n\n") +
        "This DSN switches your login to the reader role. For anyone else, give the agent their own login.\n"
        "When the source rows change, load them again"
        + (":" if source == dsn else ", with the address you gave as --source:") + "\n\n"
        f"governed-ontology load{here} --graph {graph}{from_}\n\n"
        f"Before others rely on {graph}: review {output}, set governance.approvers to real reviewers, and "
        "use `ontology propose` and `ontology approve` for the next version.")


@main.command()
@click.option("--change", required=True, metavar="[SCHEMA.][TABLE.]COLUMN",
              help="The source column to change, such as customers.email.")
@click.option("--spec", "spec_file", type=click.Path(exists=True, dir_okay=False),
              help="A spec file. Default: the applied spec of --graph.")
@click.option("--graph", help="Read the applied spec of this graph (with --dsn).")
@click.option("--dsn", envvar="ONTOLOGY_DSN", help="Database of --graph.")
@click.option("--source", envvar="ONTOLOGY_SOURCE_DSN",
              help="Optional: the source database, to tell an unknown column from one no label reads.")
@click.option("--json", "as_json", is_flag=True)
def impact(change: str, spec_file: str | None, graph: str | None, dsn: str | None, source: str | None,
           as_json: bool) -> None:
    """What in the spec depends on a source column: properties, keys, edges, row ACLs, meaning and terms.

    Reads the spec, and the source catalog with --source; never source rows or the graph. Exit code 2
    when the column is unknown or ambiguous.
    """
    import json

    from . import impact as impact_mod
    if bool(spec_file) == bool(graph):
        raise click.UsageError("give --spec or --graph")
    if spec_file:
        spec = Spec.load(spec_file)
    else:
        if not dsn:
            raise click.UsageError("--graph needs --dsn or ONTOLOGY_DSN")
        with db.connect(dsn) as conn:
            spec = governance.applied_spec(conn, graph)
    tables = None
    if source:
        with source_mod.connect(source) as conn:
            tables = introspect.spec_tables(conn, spec)
    try:
        report = impact_mod.impact(spec, change, tables)
    except ValueError as e:
        raise click.UsageError(str(e)) from e
    click.echo(json.dumps(report, indent=2) if as_json else impact_mod.render(report))
    if report["status"] in ("unknown table", "unknown column", "ambiguous"):
        sys.exit(2)


@main.command()
@DSN
@click.option("--source", envvar="ONTOLOGY_SOURCE_DSN", required=True, help="Source database, read once.")
@click.option("--graph", required=True)
@click.option("--spec", "spec_file", required=True, type=click.Path(exists=True, dir_okay=False),
              help="The proposed spec.")
@click.option("--role", "roles", multiple=True, help="Role to preview. Default: every reader in either spec.")
@click.option("--json", "as_json", is_flag=True)
def simulate(dsn: str, source: str, graph: str, spec_file: str, roles: tuple[str, ...], as_json: bool) -> None:
    """Preview, per role and label, the rows a proposed spec would add or remove, before approving it.

    Applies the approved and the proposed spec to throwaway graphs, loads both from one snapshot of the
    source, reads them as each role and rolls everything back. Needs a member of the graph's approver
    roles (or a superuser) that may create graphs; a role it cannot act as is reported as unknown.
    """
    import json

    from . import simulate as sim
    proposed = Spec.load(spec_file)
    if proposed.graph != graph:
        raise click.UsageError(f"{spec_file} is for graph {proposed.graph}, not {graph}")
    if proposed.store == "memgraph":
        raise click.ClickException("simulate is not available on the memgraph store yet")
    with db.connect(dsn) as conn, source_mod.connect(source) as src:
        try:
            approved = governance.applied_spec(conn, graph)
        except governance.GovernanceError:
            approved = None
        except psycopg.Error as e:
            raise click.ClickException(f"simulate needs a member of {graph}'s approver roles: "
                                       f"{e.diag.message_primary}") from e
        approvers = (approved or proposed).approvers
        allowed = conn.execute(
            "SELECT rolsuper OR EXISTS (SELECT 1 FROM unnest(%s::text[]) a JOIN pg_roles r ON r.rolname = a "
            "WHERE pg_has_role(current_user, r.oid, 'MEMBER')) FROM pg_roles WHERE rolname = current_user",
            (approvers,)).fetchone()[0]
        if not allowed:
            raise click.ClickException(f"simulate needs a member of {graph}'s approver roles {approvers}: "
                                       "the preview shows every role's rows")
        if not roles:
            roles = tuple(sorted({r for s in (approved, proposed) if s for l in s.labels.values() for r in l.readers}))
        report = sim.simulate(conn, src, approved, proposed, list(roles))
    if as_json:
        click.echo(json.dumps(report, indent=2))
        return
    click.echo(f"{graph}: v{report['approved_version'] or '-'} -> v{report['proposed_version']}, "
               f"rows as of {report['as_of']}")
    for role, r in report["roles"].items():
        if r["status"] != "ok":
            click.echo(f"{role}: {r['note']}")
            continue
        changed = {k: v for k, v in r["labels"].items() if v["gained"] or v["lost"] or v["granted"][0] != v["granted"][1]}
        click.echo(f"{role}: " + ("no change" if not changed else f"{len(changed)} label(s) change"))
        for name, v in changed.items():
            click.echo(f"  {name:<24} {v['approved']:>7} -> {v['proposed']:<7} +{v['gained']} -{v['lost']}"
                       + ("  (retired)" if v.get("retired") else ""))


@main.command()
@click.argument("name", required=False)
@DSN
@click.option("--graph", required=True)
@click.option("--list", "list_only", is_flag=True, help="List the rules and metrics this login may read.")
@click.option("--since", help="ISO date: only rows whose time_field is at or after it.")
@click.option("--until", help="ISO date: only rows whose time_field is before it.")
@click.option("--as-of", "as_of", help="Read the graph as it was then.")
@click.option("--known-at", "known_at", help="Read what the graph held at that moment, before later loads.")
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
def metric(name: str | None, dsn: str, graph: str, list_only: bool, since: str | None, until: str | None,
           as_of: str | None, known_at: str | None, as_json: bool) -> None:
    """Compute an approved metric as the DSN's role, the same as the MCP tool and REST /v1/metric."""
    import json

    from .mcp_server import ToolError, Tools
    tools = Tools(dsn, graph)
    try:
        if list_only or not name:
            defs = tools.definitions()
            if as_json:
                click.echo(json.dumps(defs, indent=2, default=str))
                return
            for kind in ("rules", "metrics"):
                for k, d in sorted(defs[kind].items()):
                    if "derived" in d:
                        where = f"{d['derived']['op']} of {', '.join(d['derived']['of'])}"
                    else:
                        where = f"on {d['label']} ({d.get('aggregate', d.get('operator') or 'all')})"
                    click.echo(f"{kind[:-1]:6} {k}  {where}"
                               + (f": {d['description']}" if d.get("description") else ""))
            return
        out = tools.metric(name, as_of, since, until, known_at)
    except ToolError as e:
        click.echo(f"error: {e}", err=True)
        sys.exit(1)
    if as_json:
        click.echo(json.dumps(out, indent=2, default=str))
        return
    window = "".join(f" {k} {out[k]}" for k in ("since", "until") if out.get(k))
    what = (f"{out['derived']['op']} of {', '.join(out['derived']['of'])}" if "derived" in out
            else f"{out['aggregate']}({out['field'] or '*'}) on {out['label']}")
    click.echo(f"{name}: {what}, as of {out['as_of']}{window}")
    for r in out["rows"]:
        group = ", ".join(f"{k}={v}" for k, v in r["group"].items()) or "all"
        detail = (", ".join(f"{k} {v}" for k, v in r["inputs"].items()) if "inputs" in r
                  else f"rows {r['rows']}, null_rows {r['null_rows']}")
        click.echo(f"  {group}: {r['value']}  ({detail})")
    if out.get("no_time_rows"):
        click.echo(f"  rows without a date, in no period: {out['no_time_rows']}")


def _with_role(dsn: str, role: str) -> str:
    """dsn that switches to role on connect."""
    from urllib.parse import quote
    sep = "&" if "?" in dsn else "?"
    return f"{dsn}{sep}options={quote(f'-c role={role}', safe='')}"


@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--allow-propose", is_flag=True, help="Offer a propose tool. Approve and apply are never offered.")
@click.option("--http", "http", is_flag=True,
              help="Serve many people over streamable HTTP; each bearer token in --tokens acts as its own role.")
@click.option("--tokens", "tokens_file", envvar="GOVERNED_ONTOLOGY_MCP_TOKENS",
              type=click.Path(exists=True, dir_okay=False), help="With --http: `role sha256` lines, from mcp-token.")
@click.option("--host", default="127.0.0.1", show_default=True, help="With --http: address to listen on.")
@click.option("--port", type=int, default=8000, show_default=True, help="With --http: port.")
@click.option("--public-url", help="With --http: the URL clients reach this server at, for OAuth metadata. "
                                   "Default http://HOST:PORT.")
def mcp(dsn: str, graph: str, allow_propose: bool, http: bool, tokens_file: str | None, host: str, port: int,
        public_url: str | None) -> None:
    """Serve the graph to MCP clients: over stdio as the DSN's own role, or with --http as each token's role.

    For --http the DSN's login must be NOINHERIT, not a superuser and not BYPASSRLS, and a member of every
    role in the token file: it reads nothing itself and switches to the caller's role on each tool call.
    """
    from .mcp_server import TokenFile, build, check_http_login

    if not http:
        if tokens_file:
            raise click.UsageError("--tokens needs --http")
        build(dsn, graph, allow_propose).run()
        return
    if not tokens_file:
        raise click.UsageError("--http needs --tokens (create them with `governed-ontology mcp-token`)")
    try:
        tokens = TokenFile(tokens_file)
        with db.connect(dsn) as conn:
            check_http_login(conn, tokens.roles())
        server = build(dsn, graph, allow_propose, tokens=tokens, public_url=public_url or f"http://{host}:{port}")
    except (ValueError, RuntimeError) as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"serving {graph} to {len(tokens.roles())} role(s) on http://{host}:{port}/mcp", err=True)
    server.run("streamable-http", host=host, port=port)


@main.command("mcp-token")
@click.option("--role", required=True, help="The database role this token reads as: one person or one agent.")
@click.option("--tokens", "tokens_file", envvar="GOVERNED_ONTOLOGY_MCP_TOKENS", required=True,
              type=click.Path(dir_okay=False), help="Token file to append the token's hash to.")
def mcp_token(role: str, tokens_file: str) -> None:
    """Make a key for `mcp --http` and `start --tokens`: print it once and append only its hash to the token file."""
    import os
    import re
    import secrets

    from .mcp_server import token_hash
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", role):
        raise click.UsageError("role names must be plain identifiers")
    token = secrets.token_urlsafe(32)
    fd = os.open(tokens_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:
        f.write(f"{role} {token_hash(token)}\n")
    os.chmod(tokens_file, 0o600)
    click.echo(f"token for {role} (shown once; remove its line from {tokens_file} to revoke):", err=True)
    click.echo(token)


@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--host", default="127.0.0.1", show_default=True,
              help="Address to listen on. Anything but loopback needs GOVERNED_ONTOLOGY_API_TOKEN.")
@click.option("--port", type=int, default=8080, show_default=True)
@click.option("--allow-propose", is_flag=True, help="Offer POST /v1/propose. Approve and apply are never offered.")
def api(dsn: str, graph: str, host: str, port: int, allow_propose: bool) -> None:
    """Serve a read-only REST API (OpenAPI at /openapi.json), as the DSN's own role.

    Every caller sees what that login sees; run one API per audience with its own login role.
    With GOVERNED_ONTOLOGY_API_TOKEN set, every request but /healthz needs "Authorization: Bearer <token>".
    """
    import os

    from .api import serve
    try:
        server = serve(dsn, graph, host, port, os.environ.get("GOVERNED_ONTOLOGY_API_TOKEN") or None, allow_propose)
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    click.echo(f"serving {graph} on http://{host}:{server.server_address[1]} (OpenAPI: /openapi.json)", err=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--port", type=int, default=8765, show_default=True)
@click.option("--scenarios", type=click.Path(exists=True, dir_okay=False),
              help="JSON file of side-by-side scenarios; default: derived from the spec and the load log.")
@click.option("--export", "export_dir", type=click.Path(file_okay=False),
              help="Write a static copy (page and answers as JSON) to this folder instead of serving.")
@click.option("--allowed-host", "allowed_hosts", multiple=True, metavar="HOST:PORT",
              help="Also accept this loopback Host, e.g. localhost:9000 behind a port-forward on another port. "
                   "Repeatable. The server still binds to 127.0.0.1.")
@click.option("--max-age", metavar="DURATION",
              help="In Loads, show a graph as stale after this (30m, 6h, 1d, 2w) when its loads recorded no --max-age.")
def dashboard(dsn: str, graph: str, port: int, scenarios: str | None, export_dir: str | None,
              allowed_hosts: tuple[str, ...], max_age: str | None) -> None:
    """Open a read-only dashboard on 127.0.0.1, as the DSN's own role."""
    from .dashboard import DashboardError, export, serve
    if max_age:
        _max_age(max_age)

    if export_dir:
        try:
            files = export(dsn, graph, export_dir, scenarios, max_age)
        except (DashboardError, ValueError) as e:
            raise click.ClickException(f"scenarios: {e}") from e
        click.echo(f"wrote {len(files)} files to {export_dir}: open index.html through a web server")
        return
    try:
        server = serve(dsn, graph, port, scenarios, allowed_hosts, max_age)
    except (DashboardError, ValueError) as e:
        raise click.ClickException(str(e) if str(e).startswith("--allowed-host") else f"scenarios: {e}") from e
    except OSError as e:
        raise click.ClickException(f"cannot listen on 127.0.0.1:{port} ({e.strerror}); pick another --port") from e
    click.echo(f"governed-ontology dashboard for {graph}: http://127.0.0.1:{port}  (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


@main.command()
@click.option("--dsn", envvar="ONTOLOGY_DSN", help="Database to open (env ONTOLOGY_DSN). Default: ask for it on the page.")
@click.option("--graph", help="Graph to open. Default: the only one in the database, or a list to pick from.")
@click.option("--port", type=int, default=8765, show_default=True)
@click.option("--no-browser", is_flag=True, help="Print the link without opening it.")
@click.option("--allowed-host", "allowed_hosts", multiple=True, metavar="HOST:PORT",
              help="Also accept this loopback Host, e.g. localhost:9000 behind a port-forward on another port. Repeatable.")
@click.option("--container", is_flag=True,
              help="Listen on every address of this container. Publish the port on 127.0.0.1 only (-p 127.0.0.1:8765:8765).")
@click.option("--max-age", metavar="DURATION",
              help="In Loads, show a graph as stale after this (30m, 6h, 1d, 2w) when its loads recorded no --max-age.")
@click.option("--tokens", "tokens_file", type=click.Path(exists=True, dir_okay=False),
              help="Serve a team: people sign in with a key from mcp-token and see the graph as its role. "
                   "Needs --dsn and --graph; the connection form and Build are off.")
@click.option("--host", default="127.0.0.1", show_default=True, help="With --tokens: address to listen on.")
@click.option("--public-url", help="With --tokens: the address people open, e.g. https://graph.example.com. "
                                   "Needed when --host is not loopback.")
@_llm_options
def start(dsn: str | None, graph: str | None, port: int, no_browser: bool, allowed_hosts: tuple[str, ...], container: bool,
          max_age: str | None, tokens_file: str | None, host: str, public_url: str | None, llm_describe: bool,
          llm_endpoint: str | None, llm_api_key: str | None, llm_model: str | None) -> None:
    """Open the app in your browser: connect to a database, look at its graphs, or build one from your tables.

    It answers only on this machine and only the browser that opened the link it prints. The link works once.
    With --tokens it serves a team instead: each person signs in with a key and sees what their role may see.
    """
    import webbrowser

    from . import start as start_mod
    if max_age:
        _max_age(max_age)
    if tokens_file:
        if container:
            raise click.UsageError("--container is for one person; with --tokens use --host 0.0.0.0 --public-url URL")
        _start_team(dsn, graph, tokens_file, host, port, public_url, allowed_hosts, max_age)
        return
    if host not in ("127.0.0.1", "localhost") or public_url:
        raise click.UsageError("--host and --public-url need --tokens: beyond this machine everyone signs in with a key")
    if graph and not dsn:
        raise click.UsageError("--graph needs --dsn or ONTOLOGY_DSN")
    if llm_endpoint and not llm_model:
        raise click.UsageError("name the endpoint's model with --llm-model or ONTOLOGY_LLM_MODEL")
    client = None
    if llm_describe:
        from .judge import pick_client
        try:
            client = pick_client(llm_endpoint, llm_api_key, llm_model or CLAUDE_MODEL)
        except RuntimeError as e:
            raise click.ClickException(f"{e}; or pass --no-llm-describe") from e
    app = start_mod.Start(max_age=max_age, client=client, model=llm_model or CLAUDE_MODEL)
    try:
        server = start_mod.serve(app, port, allowed_hosts, container)
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    except OSError as e:
        raise click.ClickException(f"cannot listen on port {port} ({e.strerror}); pick another --port") from e
    if dsn:
        app.begin(dsn, graph)
        if app.trouble:
            click.echo(app.trouble, err=True)
    url = app.link(allowed_hosts[0] if allowed_hosts and container else f"127.0.0.1:{server.server_address[1]}")
    click.echo(f"Open this link. It works once, for one browser:\n\n  {url}\n\nCtrl+C stops the app.")
    if not no_browser and not container:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def _start_team(dsn: str | None, graph: str | None, tokens_file: str, host: str, port: int, public_url: str | None,
                allowed_hosts: tuple[str, ...], max_age: str | None) -> None:
    from . import teams
    from .mcp_server import TokenFile
    if not dsn or not graph:
        raise click.UsageError("--tokens needs --dsn (or ONTOLOGY_DSN) and --graph")
    try:
        team = teams.Team(dsn, graph, TokenFile(tokens_file), max_age)
        team.check()
        server = teams.serve(team, host, port, public_url, allowed_hosts)
    except psycopg.Error as e:
        raise click.ClickException(f"cannot serve {graph}: {str(e).strip()}") from e
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    except OSError as e:
        raise click.ClickException(f"cannot listen on {host}:{port} ({e.strerror}); pick another --port") from e
    url = public_url or f"http://{host}:{server.server_address[1]}"
    click.echo(f"serving {graph} to {len(team.tokens.roles())} role(s) on {url}  (Ctrl+C to stop)", err=True)
    if public_url and not team.secure:
        click.echo("warning: --public-url is not https, so keys and sessions cross the network readable", err=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


@main.command("status")
@DSN
@click.option("--graph", required=True)
@click.option("--max-age", "max_age", metavar="DURATION",
              help="Fail when the last load ran longer ago than this: 30m, 6h, 1d or 2w.")
@click.option("--json", "as_json", is_flag=True, help="Print the status as JSON.")
def graph_status(dsn: str, graph: str, max_age: str | None, as_json: bool) -> None:
    """The last load, the applied version and what waits; exits 1 when the graph is stale.

    Stale: never loaded, last load older than --max-age, or a version applied after the last load.
    Run it from monitoring next to the cron job that loads.
    """
    from . import status as status_mod
    limit = _max_age(max_age) if max_age else None
    with db.connect(dsn) as conn:
        st = status_mod.check(conn, graph, limit)
    if as_json:
        import json
        click.echo(json.dumps({"graph": graph, "ok": st.ok, "problems": st.problems, "notes": st.notes,
                               "applied_version": st.applied_version, "certified_waiting": st.certified_waiting,
                               "last_load": st.last_load}, default=str, indent=2))
    else:
        last = st.last_load
        click.echo(f"{graph}: applied v{st.applied_version if st.applied_version is not None else '-'}, last load "
                   + (f"as of {last['as_of'].isoformat()} (ran {last['loaded_at'].isoformat()} by {last['loaded_by']}, "
                      f"v{last['ontology_version']})" if last else "none"))
        for n in st.notes:
            click.echo(f"note: {n}")
        for p in st.problems:
            click.echo(f"STALE: {p}")
        click.echo("ok" if st.ok else "stale")
    if not st.ok:
        sys.exit(1)
@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--since", help="Only instants from this one on (ISO 8601, or a tag).")
@click.option("--until", help="Only instants up to this one (ISO 8601, or a tag).")
@click.option("--limit", type=click.IntRange(1, 10_000), default=30, show_default=True, help="Loads, approvals and applies "
              "to list; tags are always listed.")
@click.option("--json", "as_json", is_flag=True)
def timeline(dsn: str, graph: str, since: str | None, until: str | None, limit: int, as_json: bool) -> None:
    """The instants that can be read again: loads, approvals and tags, newest first.

    Pass one as --as-of, or as as_of in a query. The graph changes only at loads. "thinned" marks an instant
    where prune deleted versions.
    """
    import json
    with db.connect(dsn) as conn:
        _not_on_memgraph(conn, graph, "timeline")
        try:
            out = instants_mod.timeline(conn, graph, _at(conn, graph, since), _at(conn, graph, until), limit)
        except instants_mod.InstantError as e:
            raise click.ClickException(str(e)) from e
    if as_json:
        click.echo(json.dumps(out, indent=2))
        return
    for e in out["events"]:
        click.echo(f"{e['as_of']:33} {e['kind']:9} {instants_mod.describe(e)}" + ("" if e["whole"] else "  [thinned]"))
    if not out["events"]:
        click.echo("no instants")
    if out["more"]:
        click.echo("older ones are left out: raise --limit or give --until")


@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--from", "start", required=True, help="The first instant (ISO 8601, or a tag).")
@click.option("--to", "end", help="The second one. Default: now.")
@click.option("--label", "labels", multiple=True, help="Only this label. Repeatable.")
@click.option("--limit", type=click.IntRange(1, 1_000_000), default=100, show_default=True,
              help="Changes to list; all are counted.")
@click.option("--json", "as_json", is_flag=True)
def changes(dsn: str, graph: str, start: str, end: str | None, labels: tuple[str, ...], limit: int,
            as_json: bool) -> None:
    """What changed between two instants: vertices and edges added, removed and changed.

    As the DSN's role sees them, by the access of a past instant (allowed then and now). For changes to
    the ontology, use `diff`.
    """
    import json

    from . import changes as changes_mod
    with db.connect(dsn) as conn:
        try:
            out = changes_mod.compare(conn, graph, _at(conn, graph, start), _at(conn, graph, end), list(labels) or None, limit)
        except (instants_mod.InstantError, backend.BackendError) as e:
            raise click.ClickException(str(e)) from e
    click.echo(json.dumps(out, indent=2, default=str) if as_json else changes_mod.render(out))


@main.command()
@click.argument("name", required=False)
@DSN
@click.option("--graph", required=True)
@click.option("--as-of", "as_of", help="The instant (ISO 8601). Default: the last load's.")
@click.option("--note", help="Why it matters. Every reader of the graph sees it in the timeline.")
@click.option("--delete", "delete", is_flag=True, help="Delete the tag. What it kept goes at the next prune.")
def tag(name: str | None, dsn: str, graph: str, as_of: str | None, note: str | None, delete: bool) -> None:
    """Name an instant and pin it: prune keeps every version valid then. Without NAME, list the tags.

    For the login that loads and the graph's approvers. The name works wherever an --as-of does.
    On Neo4j Enterprise the time slice of the instant is built now and kept.
    """
    with db.connect(dsn) as conn:
        _not_on_memgraph(conn, graph, "tag")
        if name is None:
            for t in instants_mod.tags(conn, graph):
                click.echo(f"{t['name']:24} {t['as_of'].isoformat()}  by {t['created_by']}"
                           + (f"  {t['note']}" if t["note"] else ""))
            return
        b = backend.for_connection(conn, graph)
        try:
            if delete:
                at = instants_mod.drop_tag(conn, graph, name)
            else:
                at = instants_mod.add_tag(conn, graph, name, _ts(as_of), note)
        except (ValueError, psycopg.errors.InsufficientPrivilege) as e:
            raise click.ClickException(str(e)) from e
        click.echo(f"{'deleted' if delete else 'tagged'} {name}: {graph} as of {at.isoformat()}")
        if b.name == "neo4j":
            try:
                b.pin(graph, None if delete else at)
            except (ValueError, backend.BackendError) as e:
                click.echo(f"note: no time slice was built ahead: {e}", err=True)


def _keep(text: str | None, what: str):
    from .prune import FOREVER
    from .status import parse_age
    if text is None:
        return None
    if text == "forever":
        return FOREVER
    try:
        return parse_age(text)
    except ValueError as e:
        raise click.BadParameter(str(e) + ", or forever", param_hint=what) from e


@main.command()
@DSN
@click.option("--graph", required=True)
@click.option("--before", help="Keep everything from this instant on (ISO 8601), and tagged instants.")
@click.option("--keep-all", metavar="DURATION", help="Keep every load this recent, such as 7d.")
@click.option("--keep-daily", metavar="DURATION", help="Older ones: keep the last load of each day, up to this age, such as 90d.")
@click.option("--keep-monthly", metavar="DURATION", help="Older ones: keep the last load of each month, up to this age, "
              "or forever.")
@click.option("--time-zone", help="Where a day and a month start, such as Asia/Seoul. Default: UTC.")
@click.option("--yes", is_flag=True, help="Delete. Without it, only show what would be deleted.")
@click.option("--json", "as_json", is_flag=True)
def prune(dsn: str, graph: str, before: str | None, keep_all: str | None, keep_daily: str | None, keep_monthly: str | None,
          time_zone: str | None, yes: bool, as_json: bool) -> None:
    """Delete past versions that no kept instant needs, and edges into them. Open versions stay.

    Give a cutoff (--before), or a policy: --keep-all 7d --keep-daily 90d --keep-monthly forever. Tagged
    instants are kept in both. Without --yes, shows which loads stay and which could no longer be read whole.
    Each run is recorded in governed_ontology.prune_log.
    """
    import json

    from . import prune as prune_mod
    from .cron import zone_of
    if (before is None) == (keep_all is None):
        raise click.UsageError("give --before, or --keep-all with --keep-daily and --keep-monthly")
    if keep_all is None and (keep_daily or keep_monthly):
        raise click.UsageError("--keep-daily and --keep-monthly go with --keep-all")
    try:
        policy = None if keep_all is None else prune_mod.Policy(
            _keep(keep_all, "--keep-all"), _keep(keep_daily, "--keep-daily"), _keep(keep_monthly, "--keep-monthly"))
        zone = zone_of(time_zone)
    except ValueError as e:
        raise click.ClickException(str(e)) from e
    with db.connect(dsn) as conn:
        _not_on_memgraph(conn, graph, "prune")
        at = _at(conn, graph, before)
        try:
            b = backend.for_connection(conn, graph)
            if b.name == "neo4j":
                out = b.prune(graph, at, apply=yes, policy=policy, zone=zone)
            else:
                out = prune_mod.prune(conn, graph, at, apply=yes, policy=policy, zone=zone)
        except (ValueError, backend.BackendError) as e:
            raise click.ClickException(str(e)) from e
    plan, total = out.plan, sum(out.values())
    detail = ", ".join(f"{k} {v}" for k, v in out.items()) or "nothing"
    if as_json:
        click.echo(json.dumps({"graph": graph, "applied": yes, "policy": plan.policy, "before": plan.before.isoformat(),
                               "loads": [{"as_of": l.isoformat(), "kept": why, "loses_rows": l in out.lost}
                                         for l, why in plan.loads.items()],
                               "versions": dict(out)}, indent=2))
        return
    if policy is not None:
        click.echo(f"policy: {plan.policy} (days and months in {time_zone or 'UTC'}), and tagged instants")
        why = [w for w in plan.loads.values() if w]
        click.echo(f"loads: {len(plan.loads)}, kept {len(why)} (" + ", ".join(
            f"{w} {why.count(w)}" for w in ("all", "daily", "monthly", "tagged") if w in why) + ")")
    if out.lost:
        shown = [l.isoformat() for l in out.lost[:20]]
        click.echo(f"loads that {'can' if yes else 'could'} no longer be read whole: {len(out.lost)}")
        for l in shown:
            click.echo(f"  {l}")
        if len(out.lost) > len(shown):
            click.echo(f"  and {len(out.lost) - len(shown)} more: --json lists them all")
    what = "that no kept instant needs" if policy is not None else f"that ended before {at.isoformat()}"
    if yes:
        click.echo(f"pruned {total} versions of {graph} {what}: {detail}")
    else:
        click.echo(f"would prune {total} versions of {graph} {what}: {detail}. Run again with --yes to delete them.")


if __name__ == "__main__":  # last, so that every command is defined first
    main()
