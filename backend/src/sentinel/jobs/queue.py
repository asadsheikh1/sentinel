"""The Postgres job queue (ADR-0006): enqueue, claim, heartbeat, finish, retry, dead-letter.

A job is claimed with ``SELECT … FOR UPDATE SKIP LOCKED``, so two workers never
take the same row. A running job proves it is alive by updating ``heartbeat_at``;
one whose worker died (no heartbeat for ``stale_after``) is put back by
``reap_stale``. Failures retry with exponential backoff until ``max_attempts``;
then the job is ``dead`` (the dead-letter state) and keeps its last error.

Enqueueing happens in the caller's transaction (an incident and its investigation
job commit together) and sends a ``NOTIFY`` that wakes idle workers on commit.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import Job

CHANNEL = "sentinel_jobs"
MAX_ERROR_CHARS = 2000
BACKOFF_BASE_S = 10.0
BACKOFF_MAX_S = 600.0


@dataclass(frozen=True)
class ClaimedJob:
    id: uuid.UUID
    queue: str
    kind: str
    payload: dict[str, Any]
    attempts: int  # including this one
    max_attempts: int


def backoff(attempts: int) -> timedelta:
    """10 s, 20 s, 40 s, … capped at 10 minutes."""
    return timedelta(seconds=min(BACKOFF_MAX_S, BACKOFF_BASE_S * 2 ** max(0, attempts - 1)))


async def enqueue(
    db: AsyncSession,
    queue: str,
    kind: str,
    payload: dict[str, Any],
    *,
    dedupe_key: str | None = None,
    run_after: datetime | None = None,
    priority: int = 0,
    max_attempts: int = 5,
) -> uuid.UUID | None:
    """Queue a job in the caller's transaction. None if ``dedupe_key`` already exists."""
    values: dict[str, Any] = {
        "queue": queue,
        "kind": kind,
        "payload": payload,
        "dedupe_key": dedupe_key,
        "priority": priority,
        "max_attempts": max_attempts,
    }
    if run_after is not None:
        values["run_after"] = run_after
    stmt = insert(Job).values(**values)
    if dedupe_key is not None:
        stmt = stmt.on_conflict_do_nothing(index_elements=["dedupe_key"])
    job_id: uuid.UUID | None = (await db.execute(stmt.returning(Job.id))).scalar_one_or_none()
    if job_id is not None:
        # Delivered on commit; dropped with a rollback, like the row itself.
        await db.execute(text("SELECT pg_notify(:channel, :queue)"), {"channel": CHANNEL,
                                                                     "queue": queue})  # fmt: skip
    return job_id


_CLAIM = text(
    """
    UPDATE jobs SET status = 'running', attempts = attempts + 1, locked_by = :worker,
                    locked_at = now(), heartbeat_at = now(), updated_at = now()
    WHERE id = (
        SELECT id FROM jobs
        WHERE status = 'queued' AND queue = ANY(:queues) AND run_after <= now()
        ORDER BY priority DESC, run_after, created_at
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    RETURNING id, queue, kind, payload, attempts, max_attempts
    """
)


async def claim(db: AsyncSession, queues: list[str], worker: str) -> ClaimedJob | None:
    """Take the next due job, or None. The caller commits right away."""
    row = (await db.execute(_CLAIM, {"queues": queues, "worker": worker})).one_or_none()
    if row is None:
        return None
    return ClaimedJob(
        id=row.id,
        queue=row.queue,
        kind=row.kind,
        payload=dict(row.payload),
        attempts=row.attempts,
        max_attempts=row.max_attempts,
    )


async def heartbeat(db: AsyncSession, job_id: uuid.UUID, worker: str) -> bool:
    """False if this worker no longer holds the job (it was reaped and re-claimed)."""
    result = await db.execute(
        text(
            "UPDATE jobs SET heartbeat_at = now() "
            "WHERE id = :id AND status = 'running' AND locked_by = :worker"
        ),
        {"id": job_id, "worker": worker},
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def complete(db: AsyncSession, job_id: uuid.UUID, worker: str) -> bool:
    result = await db.execute(
        text(
            "UPDATE jobs SET status = 'succeeded', locked_by = NULL, locked_at = NULL, "
            "last_error = NULL, updated_at = now() "
            "WHERE id = :id AND status = 'running' AND locked_by = :worker"
        ),
        {"id": job_id, "worker": worker},
    )
    return bool(result.rowcount)  # type: ignore[attr-defined]


async def fail(
    db: AsyncSession, job: ClaimedJob, worker: str, error: str, *, retryable: bool = True
) -> str:
    """Retry later, or give up. Returns the new status (``queued``, ``failed`` or ``dead``).

    ``failed``: the handler said retrying can't help. ``dead``: retries ran out.
    """
    if not retryable:
        new_status = "failed"
    elif job.attempts >= job.max_attempts:
        new_status = "dead"
    else:
        new_status = "queued"
    await db.execute(
        text(
            "UPDATE jobs SET status = :status, last_error = :error, locked_by = NULL, "
            "locked_at = NULL, updated_at = now(), "
            "run_after = CASE WHEN :status = 'queued' "
            "THEN now() + CAST(:delay AS interval) ELSE run_after END "
            "WHERE id = :id AND status = 'running' AND locked_by = :worker"
        ),
        {
            "status": new_status,
            "error": error[:MAX_ERROR_CHARS],
            "delay": backoff(job.attempts),
            "id": job.id,
            "worker": worker,
        },
    )
    return new_status


async def reap_stale(db: AsyncSession, stale_after: timedelta) -> int:
    """Running jobs whose worker stopped heartbeating: retry them, or dead-letter them."""
    result = await db.execute(
        text(
            """
            UPDATE jobs SET
              status = CASE WHEN attempts >= max_attempts THEN 'dead' ELSE 'queued' END,
              last_error = 'worker stopped responding (no heartbeat)',
              locked_by = NULL, locked_at = NULL, run_after = now(), updated_at = now()
            WHERE status = 'running' AND heartbeat_at < now() - CAST(:stale AS interval)
            """
        ),
        {"stale": stale_after},
    )
    return int(result.rowcount)  # type: ignore[attr-defined]


async def prune(db: AsyncSession, older_than: timedelta) -> int:
    """Delete finished jobs (succeeded, failed, dead) older than the retention."""
    result = await db.execute(
        text(
            "DELETE FROM jobs WHERE status IN ('succeeded', 'failed', 'dead') "
            "AND updated_at < now() - CAST(:age AS interval)"
        ),
        {"age": older_than},
    )
    return int(result.rowcount)  # type: ignore[attr-defined]
