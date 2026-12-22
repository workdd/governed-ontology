"""Copy the graph as it was at one instant into a new graph.

Variable-length paths (``age_vle``) ignore RLS and therefore also ignore the
``governed_ontology.as_of`` filter. When a trusted role needs path queries at a past
instant, run them on a snapshot. Row ACLs (``_acl``) are kept, and the same
spec's policy is applied to the snapshot graph.
"""

from __future__ import annotations

import copy
from datetime import datetime

import psycopg

from . import access_history, db, policy
from .audit import _valid
from .dialect import DIALECTS, Dialect, detect
from .policy import qi
from .spec import Spec


def _frozen(props: dict, at: datetime) -> dict:
    """The snapshot is the graph at one instant, so drop the validity window."""
    p = {k: v for k, v in props.items() if k not in ("_valid_from", "_valid_to")}
    p["_snapshot_of"] = at.isoformat()
    return p


def snapshot(conn: psycopg.Connection, spec: Spec, at: datetime, target: str,
             dialect: Dialect | None = None) -> Spec:
    if at.tzinfo is None:
        raise ValueError("snapshot time must be timezone-aware")
    target_spec = copy.deepcopy(spec)
    target_spec.graph = target
    then = access_history.readers_at(conn, spec.graph, at)
    for label in target_spec.labels.values():  # the copy has no loads of its own to compare with
        if then is not None and label.name in then:
            label.readers = [r for r in label.readers if access_history.could_read(conn, r, then[label.name])]
    target_spec.validate()
    d = dialect or detect(conn, spec.graph, spec.store)
    with conn.transaction():
        if any(x.graph_exists(conn, target) for x in DIALECTS.values()):
            raise ValueError(f"graph {target} already exists")
        d.ensure_graph(conn, target)
        idmap: dict[str, str] = {}
        for label in spec.vertices():
            d.ensure_label(conn, target, label.name, False)
            for gid, props in conn.execute(f"SELECT id, properties::text FROM {qi(spec.graph)}.{qi(label.name)}").fetchall():
                p = db.loads(props)
                if not _valid(p, at):
                    continue
                p = _frozen(p, at)
                (new_id,) = conn.execute(
                    f"INSERT INTO {qi(target)}.{qi(label.name)} (properties) VALUES (%s::{d.props}) RETURNING id",
                    (db.dumps(p),),
                ).fetchone()
                idmap[str(gid)] = str(new_id)
        for label in spec.edges():
            d.ensure_label(conn, target, label.name, True)
            rows = conn.execute(
                f"SELECT start_id, end_id, properties::text FROM {qi(spec.graph)}.{qi(label.name)}"
            ).fetchall()
            for s, e, props in rows:
                p = db.loads(props)
                if _valid(p, at) and str(s) in idmap and str(e) in idmap:
                    p = _frozen(p, at)
                    conn.execute(
                        f"INSERT INTO {qi(target)}.{qi(label.name)} (start_id, end_id, properties) "
                        f"VALUES (%s::{d.gid}, %s::{d.gid}, %s::{d.props})",
                        (idmap[str(s)], idmap[str(e)], db.dumps(p)),
                    )
        conn.execute(policy.render(target_spec, transaction=False, dialect=d))
    return target_spec
