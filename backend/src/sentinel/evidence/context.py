"""What an investigation knows before it queries any telemetry store.

``load_context`` reads the incident and SENTINEL's own records once (entities and
their neighbours, signals, deployments, error groups, change events, health
checks) into plain dataclasses. Collectors then work only from this context and
the telemetry clients, so they can be tested without a database.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import (
    Deployment,
    Entity,
    EntityRelation,
    EntityType,
    ErrorGroup,
    Event,
    EventType,
    HealthCheck,
    Incident,
    IncidentEntity,
    IncidentSignal,
    Signal,
)
from sentinel.telemetry import TimeRange

# How far before the incident (or its deployment) collection looks, for a baseline.
BASELINE = timedelta(minutes=30)
MAX_WINDOW = timedelta(hours=2)
# Caps on how many entities of each type one investigation collects for.
MAX_ENTITIES = {
    EntityType.SERVICE: 6,
    EntityType.HOST: 2,
    EntityType.CONTAINER: 6,
    EntityType.ENDPOINT: 3,
    EntityType.DATABASE: 2,
}
# Event types that are changes to the environment (not observations of it).
CHANGE_EVENTS = (EventType.CLOUD_CHANGE, EventType.PUSH, EventType.WORKFLOW_RUN)


@dataclass(frozen=True)
class EntityInfo:
    id: uuid.UUID
    type: EntityType
    key: str
    name: str
    attributes: dict[str, Any]
    role: str  # "origin", "affected" (in the incident) or "related" (a neighbour)

    @property
    def namespace(self) -> str | None:
        return self.attributes.get("service.namespace") or None

    @property
    def host(self) -> str | None:
        """A container's host, from its key ``<host>/<container>``."""
        if self.type is EntityType.CONTAINER and "/" in self.key:
            host = self.key.split("/", 1)[0]
            return None if host == "unknown" else host
        return self.key if self.type is EntityType.HOST else None


@dataclass(frozen=True)
class RelationInfo:
    source: uuid.UUID
    target: uuid.UUID
    relation: str


@dataclass(frozen=True)
class SignalInfo:
    id: uuid.UUID
    kind: str
    status: str
    severity: str
    title: str
    entity_id: uuid.UUID | None
    service_name: str | None
    starts_at: datetime
    ends_at: datetime | None
    labels: dict[str, Any]
    payload: dict[str, Any]


@dataclass(frozen=True)
class DeploymentInfo:
    id: uuid.UUID
    service_name: str
    entity_id: uuid.UUID | None
    environment: str
    version: str | None
    commit_sha: str | None
    previous_commit_sha: str | None
    deployed_at: datetime
    deployed_by: str | None
    source: str
    status: str
    suspected: bool  # the one Step 12 linked to the incident


@dataclass(frozen=True)
class ErrorGroupInfo:
    id: uuid.UUID
    scope_key: str
    entity_id: uuid.UUID | None
    service_name: str | None
    exception_type: str
    message: str
    top_frame: str
    first_seen: datetime
    last_seen: datetime
    total_count: int
    minute_counts: dict[str, int]
    sample_trace_ids: list[str]
    sample_log: dict[str, Any]


@dataclass(frozen=True)
class EventInfo:
    id: uuid.UUID
    type: str
    occurred_at: datetime
    entity_ids: list[uuid.UUID]
    severity: str | None
    payload: dict[str, Any]


@dataclass(frozen=True)
class CheckInfo:
    id: uuid.UUID
    name: str
    kind: str
    target: str
    entity_id: uuid.UUID | None
    state: str
    state_changed_at: datetime | None


@dataclass
class InvestigationContext:
    incident_id: uuid.UUID
    incident_ref: str
    title: str
    severity: str
    started_at: datetime
    detected_at: datetime
    window: TimeRange
    pivot: datetime  # what "before" and "after" are measured around
    entities: list[EntityInfo] = field(default_factory=list)
    relations: list[RelationInfo] = field(default_factory=list)
    signals: list[SignalInfo] = field(default_factory=list)
    deployments: list[DeploymentInfo] = field(default_factory=list)
    error_groups: list[ErrorGroupInfo] = field(default_factory=list)
    events: list[EventInfo] = field(default_factory=list)  # changes and probe states
    checks: list[CheckInfo] = field(default_factory=list)

    def of_type(self, kind: EntityType) -> list[EntityInfo]:
        return [e for e in self.entities if e.type is kind]

    def entity(self, entity_id: uuid.UUID | None) -> EntityInfo | None:
        return next((e for e in self.entities if e.id == entity_id), None)


def collection_window(
    started_at: datetime, deploy_times: list[datetime], now: datetime
) -> tuple[TimeRange, datetime]:
    """(window, pivot): from a baseline before the earliest of the incident and its
    deployments, to now, at most two hours. The pivot is the latest deployment
    before the incident, else the incident's start."""
    before = [t for t in deploy_times if t <= started_at]
    pivot = max(before) if before else started_at
    start = min([started_at, *deploy_times]) - BASELINE
    end = max(now, started_at + timedelta(minutes=1))
    start = max(start, end - MAX_WINDOW)
    return TimeRange(start, end), pivot


def _entity(e: Entity, role: str) -> EntityInfo:
    return EntityInfo(e.id, e.type, e.key, e.display_name, dict(e.attributes or {}), role)


async def _scope(
    db: AsyncSession, incident_id: uuid.UUID
) -> tuple[list[EntityInfo], list[RelationInfo]]:
    """The incident's entities, then their direct neighbours, capped per type."""
    rows = (
        await db.execute(
            select(Entity, IncidentEntity.role)
            .join(IncidentEntity, IncidentEntity.entity_id == Entity.id)
            .where(IncidentEntity.incident_id == incident_id)
            .order_by(IncidentEntity.added_at)
        )
    ).all()
    own = [_entity(e, role) for e, role in rows]
    ids = [e.id for e in own]
    relations: list[RelationInfo] = []
    neighbours: list[EntityInfo] = []
    if ids:
        rels = (
            await db.scalars(
                select(EntityRelation).where(
                    or_(
                        EntityRelation.from_entity_id.in_(ids),
                        EntityRelation.to_entity_id.in_(ids),
                    )
                )
            )
        ).all()
        relations = [RelationInfo(r.from_entity_id, r.to_entity_id, r.relation) for r in rels]
        other = {r.source for r in relations} | {r.target for r in relations}
        other -= set(ids)
        if other:
            found = (await db.scalars(select(Entity).where(Entity.id.in_(other)))).all()
            neighbours = [_entity(e, "related") for e in sorted(found, key=lambda x: x.key)]
    entities: list[EntityInfo] = []
    counts: dict[EntityType, int] = {}
    for e in [*own, *neighbours]:  # the incident's own entities first
        if counts.get(e.type, 0) >= MAX_ENTITIES.get(e.type, 2):
            continue
        counts[e.type] = counts.get(e.type, 0) + 1
        entities.append(e)
    kept = {e.id for e in entities}
    relations = [r for r in relations if r.source in kept and r.target in kept]
    return entities, relations


async def load_context(
    db: AsyncSession, incident_id: uuid.UUID, *, now: datetime, deploy_lookback: timedelta
) -> InvestigationContext | None:
    incident = await db.get(Incident, incident_id)
    if incident is None:
        return None
    entities, relations = await _scope(db, incident.id)
    services = sorted({e.name for e in entities if e.type is EntityType.SERVICE})
    entity_ids = [e.id for e in entities]

    signals = (
        await db.scalars(
            select(Signal)
            .join(IncidentSignal, IncidentSignal.signal_id == Signal.id)
            .where(IncidentSignal.incident_id == incident.id)
            .order_by(Signal.starts_at)
        )
    ).all()
    service_names = sorted({*services, *(s.service_name for s in signals if s.service_name)})

    since = incident.started_at - deploy_lookback
    deployments = (
        await db.scalars(
            select(Deployment)
            .where(
                or_(
                    Deployment.service_name.in_(service_names),
                    Deployment.id == incident.suspected_deployment_id,
                ),
                Deployment.deployed_at >= since,
                Deployment.deployed_at <= now,
            )
            .order_by(Deployment.deployed_at.desc())
            .limit(10)
        )
    ).all()
    window, pivot = collection_window(
        incident.started_at,
        [d.deployed_at for d in deployments if d.deployed_at <= incident.started_at],
        now,
    )

    groups = (
        await db.scalars(
            select(ErrorGroup)
            .where(
                or_(
                    ErrorGroup.entity_id.in_(entity_ids),
                    ErrorGroup.service_name.in_(service_names),
                ),
                ErrorGroup.last_seen >= window.start,
            )
            .order_by(ErrorGroup.last_seen.desc())
            .limit(50)
        )
    ).all()

    events = (
        await db.scalars(
            select(Event)
            .where(
                Event.occurred_at >= window.start,
                Event.occurred_at <= window.end,
                or_(
                    Event.type.in_(CHANGE_EVENTS),
                    and_(Event.type == EventType.PROBE_STATE, Event.entity_ids.overlap(entity_ids)),
                ),
            )
            .order_by(Event.occurred_at)
            .limit(100)
        )
    ).all()

    checks = (
        await db.scalars(select(HealthCheck).where(HealthCheck.entity_id.in_(entity_ids)))
    ).all()

    return InvestigationContext(
        incident_id=incident.id,
        incident_ref=incident.ref,
        title=incident.title,
        severity=incident.severity.value,
        started_at=incident.started_at,
        detected_at=incident.detected_at,
        window=window,
        pivot=pivot,
        entities=entities,
        relations=relations,
        signals=[
            SignalInfo(
                s.id,
                s.kind.value,
                s.status.value,
                s.severity,
                s.title,
                s.entity_id,
                s.service_name,
                s.starts_at,
                s.ends_at,
                dict(s.labels),
                dict(s.payload),
            )
            for s in signals
        ],
        deployments=[
            DeploymentInfo(
                d.id,
                d.service_name,
                d.entity_id,
                d.environment,
                d.version,
                d.commit_sha,
                d.previous_commit_sha,
                d.deployed_at,
                d.deployed_by,
                d.source,
                d.status,
                d.id == incident.suspected_deployment_id,
            )
            for d in deployments
        ],
        error_groups=[
            ErrorGroupInfo(
                g.id,
                g.scope_key,
                g.entity_id,
                g.service_name,
                g.exception_type,
                g.normalized_message,
                g.top_frame,
                g.first_seen,
                g.last_seen,
                g.total_count,
                dict(g.minute_counts),
                list(g.sample_trace_ids),
                dict(g.sample_log),
            )
            for g in groups
        ],
        events=[
            EventInfo(
                e.id, e.type.value, e.occurred_at, list(e.entity_ids), e.severity, dict(e.payload)
            )
            for e in events
        ],
        checks=[
            CheckInfo(
                c.id, c.name, c.kind.value, c.target, c.entity_id, c.state.value, c.state_changed_at
            )
            for c in checks
        ],
    )
