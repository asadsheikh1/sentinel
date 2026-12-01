"""Investigation jobs: queued with each new incident, run by the worker (Step 17).

``enqueue`` puts one ``investigate`` job per incident and trigger on the
``investigations`` queue (de-duplicated), due a little after the incident opens
so related signals have been grouped and the telemetry shows the change.

``handle`` runs it: load the incident's context, run every collector, and save the
evidence. Step 18 adds the analysis (the RCA graph) after collection.
"""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sentinel.config import Settings
from sentinel.db.engine import session_scope
from sentinel.db.models import Incident, IncidentEvent, Investigation, InvestigationStep
from sentinel.evidence.collect import collect
from sentinel.evidence.collectors.base import Clients
from sentinel.evidence.context import load_context
from sentinel.evidence.models import prepare
from sentinel.evidence.store import save
from sentinel.jobs import queue
from sentinel.jobs.queue import ClaimedJob
from sentinel.jobs.worker import PermanentJobError

log = structlog.get_logger("sentinel.incidents")

QUEUE = "investigations"
KIND = "investigate"
SYSTEM = "system"


async def enqueue(
    db: AsyncSession,
    incident_id: uuid.UUID,
    *,
    trigger: str = "auto",
    delay: timedelta = timedelta(0),
    now: datetime | None = None,
) -> bool:
    """True if a new job was queued (False: one for this incident and trigger exists)."""
    run_after = (now or datetime.now(UTC)) + delay if delay else None
    job_id = await queue.enqueue(
        db,
        QUEUE,
        KIND,
        {"incident_id": str(incident_id), "trigger": trigger},
        dedupe_key=f"{KIND}:{incident_id}:{trigger}",
        run_after=run_after,
        max_attempts=3,
    )
    return job_id is not None


def _utcnow() -> datetime:
    return datetime.now(UTC)


class _Steps:
    """Writes ``investigation_steps`` rows as the investigation goes (each its own commit)."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession], investigation_id: uuid.UUID):
        self.sessions = sessions
        self.investigation_id = investigation_id
        self.seq = 0

    async def start(self, node: str, message: str) -> int:
        async with session_scope(self.sessions) as db:
            last = await db.scalar(
                select(InvestigationStep.seq)
                .where(InvestigationStep.investigation_id == self.investigation_id)
                .order_by(InvestigationStep.seq.desc())
                .limit(1)
            )
            self.seq = (last or 0) + 1
            db.add(
                InvestigationStep(
                    investigation_id=self.investigation_id, seq=self.seq, node=node,
                    status="running", started_at=_utcnow(), message=message,
                )
            )  # fmt: skip
        return self.seq

    async def finish(
        self, seq: int, status: str, message: str, data: dict[str, Any] | None = None
    ) -> None:
        async with session_scope(self.sessions) as db:
            step = await db.scalar(
                select(InvestigationStep).where(
                    InvestigationStep.investigation_id == self.investigation_id,
                    InvestigationStep.seq == seq,
                )
            )
            if step is not None:
                step.status = status
                step.finished_at = _utcnow()
                step.message = message
                step.data = data or {}


async def _begin(
    sessions: async_sessionmaker[AsyncSession], job: ClaimedJob, incident_id: uuid.UUID
) -> uuid.UUID:
    """The investigation row for this job (reused when the job is retried)."""
    async with session_scope(sessions) as db:
        incident = await db.get(Incident, incident_id)
        if incident is None:
            raise PermanentJobError(f"incident {incident_id} no longer exists")
        inv = await db.scalar(select(Investigation).where(Investigation.job_id == job.id))
        if inv is None:
            inv = Investigation(
                incident_id=incident_id,
                job_id=job.id,
                trigger=str(job.payload.get("trigger", "auto")),
                status="running",
            )
            db.add(inv)
        inv.status = "running"
        inv.started_at = _utcnow()
        inv.finished_at = None
        inv.error = None
        await db.flush()
        db.add(
            IncidentEvent(
                incident_id=incident_id, type="investigation_started", actor=SYSTEM,
                data={"investigation_id": str(inv.id), "attempt": job.attempts},
            )
        )  # fmt: skip
        return inv.id


async def _end(
    sessions: async_sessionmaker[AsyncSession],
    investigation_id: uuid.UUID,
    status: str,
    *,
    stats: dict[str, Any],
    error: str | None = None,
) -> None:
    async with session_scope(sessions) as db:
        inv = await db.get(Investigation, investigation_id)
        if inv is None:
            return
        inv.status = status
        inv.finished_at = _utcnow()
        inv.error = error
        inv.stats = stats
        db.add(
            IncidentEvent(
                incident_id=inv.incident_id, type="investigation_finished", actor=SYSTEM,
                data={"investigation_id": str(inv.id), "status": status,
                      "evidence": stats.get("evidence", 0), "error": error},
            )
        )  # fmt: skip


async def handle(
    job: ClaimedJob,
    *,
    sessions: async_sessionmaker[AsyncSession],
    settings: Settings,
    clients: Clients,
) -> None:
    try:
        incident_id = uuid.UUID(str(job.payload["incident_id"]))
    except (KeyError, ValueError) as e:
        raise PermanentJobError(f"bad payload: {job.payload!r}") from e

    investigation_id = await _begin(sessions, job, incident_id)
    steps = _Steps(sessions, investigation_id)
    log.info("investigation_started", incident=str(incident_id), attempt=job.attempts)
    try:
        seq = await steps.start("load_context", "Reading the incident and its entities")
        async with session_scope(sessions) as db:
            ctx = await load_context(
                db, incident_id, now=_utcnow(),
                deploy_lookback=timedelta(seconds=settings.deploy_lookback_s),
            )  # fmt: skip
        if ctx is None:
            raise PermanentJobError(f"incident {incident_id} no longer exists")
        await steps.finish(
            seq, "succeeded",
            f"{len(ctx.entities)} entities, {len(ctx.signals)} signals, "
            f"{len(ctx.deployments)} deployments",
            {"window": [ctx.window.start.isoformat(), ctx.window.end.isoformat()],
             "pivot": ctx.pivot.isoformat(),
             "entities": [f"{e.type.value}:{e.name} ({e.role})" for e in ctx.entities]},
        )  # fmt: skip

        seq = await steps.start("collect_evidence", "Querying logs, metrics, traces and records")
        collection = await collect(clients, ctx, timeout_s=settings.collector_timeout_s)
        runs = [r.__dict__ for r in collection.runs]
        ok = len(collection.runs) - collection.failed
        await steps.finish(
            seq, "succeeded" if ok else "failed",
            f"{ok} of {len(collection.runs)} collectors succeeded, "
            f"{len(collection.drafts)} evidence items",
            {"collectors": runs},
        )  # fmt: skip
        if collection.runs and not ok:
            raise RuntimeError("every collector failed")

        seq = await steps.start("save_evidence", "Redacting, capping and saving the evidence")
        prepared = [prepare(d) for d in collection.drafts]
        async with session_scope(sessions) as db:
            rows = await save(db, incident_id, prepared, investigation_id=investigation_id)
        kinds: dict[str, int] = {}
        for p in prepared:
            kinds[p.kind.value] = kinds.get(p.kind.value, 0) + 1
        await steps.finish(
            seq, "succeeded",
            f"Saved E-{rows[0].seq}…E-{rows[-1].seq}" if rows else "No evidence to save",
            {"kinds": kinds, "suspicious": sum(p.suspicious_content for p in prepared)},
        )  # fmt: skip
        stats = {
            "evidence": len(rows),
            "kinds": kinds,
            "collectors": len(collection.runs),
            "collectors_failed": collection.failed,
            "attempt": job.attempts,
        }
        await _end(sessions, investigation_id, "succeeded", stats=stats)
        log.info("investigation_finished", incident=str(incident_id), evidence=len(rows),
                 collectors_failed=collection.failed)  # fmt: skip
    except Exception as exc:  # cancellation propagates; the reaper re-queues the job
        error = f"{type(exc).__name__}: {exc}"[:500]
        try:
            await _end(sessions, investigation_id, "failed", stats={"attempt": job.attempts},
                       error=error)  # fmt: skip
        except Exception:  # the job's own failure is what matters; the reaper/retry follows
            log.warning("investigation_status_not_saved", investigation=str(investigation_id))
        raise
