"""Evidence from SENTINEL's own records: probe history, telemetry gaps, changes.

The probe history also queries Prometheus (the probe's success over time); the rest
is read from the investigation context, which ``load_context`` filled from Postgres.
"""

from datetime import datetime

from sentinel.db.models import EvidenceKind
from sentinel.evidence.collectors.base import Clients, Shared, hhmm, source, thin
from sentinel.evidence.context import EntityInfo, InvestigationContext
from sentinel.evidence.models import EvidenceDraft
from sentinel.telemetry import Selector, Template


def _minutes(a: datetime, b: datetime) -> str:
    m = round((b - a).total_seconds() / 60)
    return f"{abs(m)} min {'before' if m >= 0 else 'after'}"


async def endpoint(
    clients: Clients, ctx: InvestigationContext, entity: EntityInfo, shared: Shared
) -> list[EvidenceDraft]:
    """Each health check of the endpoint: success over the window, and its state changes."""
    drafts = []
    for check in [c for c in ctx.checks if c.entity_id == entity.id]:
        result = await clients.prometheus.range(
            Template.SERIES, Selector(check_id=check.id), ctx.window, metric="probe_success"
        )
        points = [p for s in result.series for p in s.points]
        failed = sum(1 for _, v in points if v == 0)
        changes = [
            {
                "at": e.occurred_at.isoformat(),
                "from": e.payload.get("from"),
                "to": e.payload.get("to"),
            }
            for e in ctx.events
            if e.type == "probe_state" and entity.id in e.entity_ids
        ]
        if not points and not changes:
            continue
        since = (
            f", {check.state} since {hhmm(check.state_changed_at)}"
            if check.state_changed_at
            else ""
        )
        summary = (
            f"{check.name} ({check.kind} {check.target}): {failed} of {len(points)} probes "
            f"failed in the window{since}"
        )
        drafts.append(
            EvidenceDraft(
                kind=EvidenceKind.PROBE_HISTORY,
                summary=summary,
                source=source("prometheus", result.query, ctx.window, check_id=str(check.id)),
                payload={
                    "check": {
                        "id": str(check.id),
                        "name": check.name,
                        "kind": check.kind,
                        "target": check.target,
                        "state": check.state,
                    },
                    "success": thin(sorted(points)),
                    "failed": failed,
                    "probes": len(points),
                    "state_changes": changes,
                },
                entity_id=entity.id,
                truncated=result.truncated,
            )
        )
    return drafts


def telemetry_gaps(ctx: InvestigationContext) -> list[EvidenceDraft]:
    """Each telemetry-gap signal of the incident, with the classification behind it."""
    drafts = []
    for s in [s for s in ctx.signals if s.kind == "telemetry_gap"]:
        p = s.payload
        summary = (
            f"{s.title} (since {hhmm(s.starts_at)}, {s.status}); "
            f"classified {p.get('classification', 'unknown')}"
        )
        drafts.append(
            EvidenceDraft(
                kind=EvidenceKind.TELEMETRY_GAP,
                summary=summary,
                source={"store": "sentinel", "table": "signals", "id": str(s.id)},
                payload={
                    "title": s.title,
                    "status": s.status,
                    "severity": s.severity,
                    "since": s.starts_at.isoformat(),
                    "ended": s.ends_at.isoformat() if s.ends_at else None,
                    **{k: v for k, v in p.items() if k != "title"},
                },
                entity_id=s.entity_id,
            )
        )
    return drafts


def changes(ctx: InvestigationContext) -> list[EvidenceDraft]:
    """Deployments of the services involved, and other changes in the window."""
    drafts = []
    for d in ctx.deployments:
        rel = _minutes(d.deployed_at, ctx.started_at)
        commit = f" {d.commit_sha[:12]}" if d.commit_sha else ""
        version = f" {d.version}" if d.version else ""
        linked = " (linked to the incident)" if d.suspected else ""
        drafts.append(
            EvidenceDraft(
                kind=EvidenceKind.DEPLOYMENT,
                summary=(
                    f"{d.service_name} deployed{version}{commit} at {hhmm(d.deployed_at)}, "
                    f"{rel} the incident started; {d.status}{linked}"
                ),
                source={"store": "sentinel", "table": "deployments", "id": str(d.id)},
                payload={
                    "service": d.service_name,
                    "environment": d.environment,
                    "version": d.version,
                    "commit_sha": d.commit_sha,
                    "previous_commit_sha": d.previous_commit_sha,
                    "deployed_at": d.deployed_at.isoformat(),
                    "deployed_by": d.deployed_by,
                    "source": d.source,
                    "status": d.status,
                    "minutes_before_incident": round(
                        (ctx.started_at - d.deployed_at).total_seconds() / 60, 1
                    ),
                    "linked_to_incident": d.suspected,
                },
                entity_id=d.entity_id,
            )
        )
    for e in [e for e in ctx.events if e.type != "probe_state"]:
        what = e.payload.get("summary") or e.payload.get("title") or e.type.replace("_", " ")
        drafts.append(
            EvidenceDraft(
                kind=EvidenceKind.CHANGE_EVENT,
                summary=f"{e.type.replace('_', ' ')} at {hhmm(e.occurred_at)}: {str(what)[:150]}",
                source={"store": "sentinel", "table": "events", "id": str(e.id)},
                payload={
                    "type": e.type,
                    "occurred_at": e.occurred_at.isoformat(),
                    "severity": e.severity,
                    "details": e.payload,
                },
                entity_id=e.entity_ids[0] if e.entity_ids else None,
            )
        )
    return drafts
