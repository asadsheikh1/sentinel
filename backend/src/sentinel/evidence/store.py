"""Saving and reading evidence. IDs (``E-n``) are numbered per incident, without gaps."""

import uuid
from collections.abc import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from sentinel.db.models import Evidence, Incident
from sentinel.evidence.models import PreparedEvidence


async def save(
    db: AsyncSession,
    incident_id: uuid.UUID,
    items: Sequence[PreparedEvidence],
    *,
    investigation_id: uuid.UUID | None = None,
    collected_by: str = "collector",
) -> list[Evidence]:
    """Number and insert ``items`` in the caller's transaction.

    The incident row is locked first, so two investigations of one incident can't
    take the same numbers (the unique constraint would reject it anyway).
    """
    if not items:
        return []
    await db.execute(select(Incident.id).where(Incident.id == incident_id).with_for_update())
    last = await db.scalar(
        select(func.coalesce(func.max(Evidence.seq), 0)).where(Evidence.incident_id == incident_id)
    )
    rows = [
        Evidence(
            incident_id=incident_id,
            investigation_id=investigation_id,
            seq=int(last or 0) + i,
            kind=item.kind.value,
            entity_id=item.entity_id,
            summary=item.summary,
            source=item.source,
            payload=item.payload,
            truncated=item.truncated,
            redactions=item.redactions,
            suspicious_content=item.suspicious_content,
            collected_by=collected_by,
        )
        for i, item in enumerate(items, start=1)
    ]
    db.add_all(rows)
    await db.flush()
    return rows


async def of_incident(db: AsyncSession, incident_id: uuid.UUID) -> Sequence[Evidence]:
    return (
        await db.scalars(
            select(Evidence).where(Evidence.incident_id == incident_id).order_by(Evidence.seq)
        )
    ).all()
