"""Run every collector for an investigation, in parallel, each with its own time limit.

One collector failing (a store down, a timeout) never loses the others' evidence:
each run is recorded with its outcome, which is what "collector coverage" and
"tool execution success rate" are measured from.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import structlog

from sentinel.db.models import EntityType, EvidenceKind
from sentinel.evidence.collectors import entities, records
from sentinel.evidence.collectors.affected import affected_entities
from sentinel.evidence.collectors.base import Clients, Shared
from sentinel.evidence.context import EntityInfo, InvestigationContext
from sentinel.evidence.models import EvidenceDraft

log = structlog.get_logger("sentinel.evidence")

EntityCollector = Callable[
    [Clients, InvestigationContext, EntityInfo, Shared], Awaitable[list[EvidenceDraft]]
]
COLLECTORS: dict[EntityType, EntityCollector] = {
    EntityType.SERVICE: entities.service,
    EntityType.HOST: entities.host,
    EntityType.CONTAINER: entities.container,
    EntityType.ENDPOINT: records.endpoint,
}


@dataclass
class CollectorRun:
    collector: str
    entity: str | None
    ok: bool
    evidence: int
    duration_ms: int
    error: str | None = None


@dataclass
class Collection:
    drafts: list[EvidenceDraft] = field(default_factory=list)
    runs: list[CollectorRun] = field(default_factory=list)

    @property
    def failed(self) -> int:
        return sum(1 for r in self.runs if not r.ok)


async def _run(
    name: str,
    entity: EntityInfo | None,
    job: Callable[[], Awaitable[list[EvidenceDraft]]],
    timeout_s: float,
) -> tuple[CollectorRun, list[EvidenceDraft]]:
    label = f"{entity.type.value}:{entity.name}" if entity else None
    started = time.monotonic()
    try:
        async with asyncio.timeout(timeout_s):
            drafts = await job()
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # one collector's failure is recorded, not raised
        ms = int((time.monotonic() - started) * 1000)
        error = f"{type(exc).__name__}: {exc}"[:300]
        log.warning("collector_failed", collector=name, entity=label, error=error)
        return CollectorRun(name, label, False, 0, ms, error), []
    ms = int((time.monotonic() - started) * 1000)
    return CollectorRun(name, label, True, len(drafts), ms), drafts


async def collect(
    clients: Clients, ctx: InvestigationContext, *, timeout_s: float = 60.0
) -> Collection:
    shared = Shared()
    jobs = []
    for entity in ctx.entities:
        collector = COLLECTORS.get(entity.type)
        if collector is None:
            continue

        def job(
            c: EntityCollector = collector, e: EntityInfo = entity
        ) -> Awaitable[list[EvidenceDraft]]:
            return c(clients, ctx, e, shared)

        jobs.append(_run(entity.type.value, entity, job, timeout_s))

    async def from_records() -> list[EvidenceDraft]:
        return records.changes(ctx) + records.telemetry_gaps(ctx)

    jobs.append(_run("changes_and_gaps", None, from_records, timeout_s))
    result = Collection()
    seen_groups: set[str] = set()
    for run, drafts in await asyncio.gather(*jobs):
        result.runs.append(run)
        for d in drafts:
            # An error group can match two entities (a container, and the service its
            # logs are labelled with): keep it once.
            if d.kind is EvidenceKind.ERROR_GROUP:
                key = str(d.source.get("id"))
                if key in seen_groups:
                    continue
                seen_groups.add(key)
            result.drafts.append(d)

    # Needs the traces the service collectors found, so it runs last.
    async def topology() -> list[EvidenceDraft]:
        return affected_entities(ctx, shared)

    run, drafts = await _run("affected_entities", None, topology, timeout_s)
    result.runs.append(run)
    result.drafts.extend(drafts)
    return result
