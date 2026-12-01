"""Affected-entity analysis: how far the problem reaches, from traces and topology.

Two independent views, both deterministic:

* traces: in error traces, which service's span errs first (the deepest error span)
  and which services carry the error back to the caller;
* topology: the incident's entities and how they relate (``runs_on``, ``uses``,
  ``fronts``), so a host problem under several services is visible as one cause.
"""

from collections import Counter

from sentinel.db.models import EvidenceKind
from sentinel.evidence.collectors.base import Shared
from sentinel.evidence.collectors.traces import error_origin
from sentinel.evidence.context import InvestigationContext
from sentinel.evidence.models import EvidenceDraft


def affected_entities(ctx: InvestigationContext, shared: Shared) -> list[EvidenceDraft]:
    # Origins are counted on the traces of the incident's own services; a neighbour's
    # errors (say, a worker restarting) mustn't outvote them. Neighbours count only
    # when the incident's services have no error traces.
    own = {e.name for e in ctx.entities if e.role != "related"}
    every = {t.trace_id: t for ts in shared.traces.values() for t in ts}
    mine = {t.trace_id: t for svc, ts in shared.traces.items() if svc in own for t in ts}
    errored = [t for t in mine.values() if t.has_error] or [
        t for t in every.values() if t.has_error
    ]
    origins: Counter[str] = Counter()
    carriers: Counter[str] = Counter()
    for t in errored:
        origin = error_origin(t)
        if origin is None:
            continue
        origins[origin.service] += 1
        for s in t.spans:
            if s.error and s.service != origin.service:
                carriers[s.service] += 1

    by_id = {e.id: e for e in ctx.entities}
    relations = [
        {
            "from": f"{by_id[r.source].type.value}:{by_id[r.source].name}",
            "relation": r.relation,
            "to": f"{by_id[r.target].type.value}:{by_id[r.target].name}",
        }
        for r in ctx.relations
    ]
    # Entities that several of the incident's entities depend on (a shared host, a database).
    in_incident = {e.id for e in ctx.entities if e.role != "related"}
    shared_deps: Counter[str] = Counter()
    for r in ctx.relations:
        if r.source in in_incident and r.relation in ("runs_on", "uses"):
            target = by_id[r.target]
            shared_deps[f"{target.type.value}:{target.name}"] += 1

    if not errored and not ctx.relations:
        return []
    parts = []
    if origins:
        top, n = origins.most_common(1)[0]
        parts.append(f"errors start in {top} in {n} of {len(errored)} error traces")
        # A service can carry another origin's error in a minority of traces; it's
        # already named as the origin, so don't list it again.
        reach = [s for s, _ in carriers.most_common() if s != top][:4]
        if reach:
            parts.append("then reach " + ", ".join(reach))
    common = [(name, n) for name, n in shared_deps.most_common(3) if n > 1]
    if common:
        parts.append(
            "shared by several involved entities: "
            + ", ".join(f"{name} ({n})" for name, n in common)
        )
    involved = [e for e in ctx.entities if e.role != "related"]
    parts.append(
        f"{len(involved)} entities in the incident, {len(ctx.entities) - len(involved)} related"
    )
    return [
        EvidenceDraft(
            kind=EvidenceKind.AFFECTED_ENTITIES,
            summary="; ".join(parts),
            source={"store": "sentinel", "derived_from": ["traces", "entity_relations"]},
            payload={
                "entities": [
                    {"type": e.type.value, "name": e.name, "key": e.key, "role": e.role}
                    for e in ctx.entities
                ],
                "relations": relations,
                "error_origins": dict(origins.most_common()),
                "error_carriers": dict(carriers.most_common()),
                "error_traces": len(errored),
                "shared_dependencies": dict(shared_deps.most_common()),
            },
        )
    ]
