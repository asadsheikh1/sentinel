"""Investigations, their steps, and the evidence they collect (Step 17).

Evidence is a redacted, size-capped snapshot of telemetry or SENTINEL's own
records, numbered per incident (``E-1``, ``E-2``, …) so analyses can cite it.
It is immutable: a trigger rejects UPDATE, and the app role can't DELETE it.
"""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sentinel.db.base import Base, UUIDPrimaryKey


class EvidenceKind(enum.StrEnum):
    LOG_EXCERPT = "log_excerpt"
    ERROR_GROUP = "error_group"
    METRIC_SERIES = "metric_series"
    METRIC_COMPARISON = "metric_comparison"
    TRACE = "trace"
    DEPLOYMENT = "deployment"
    # Step 17 additions (approved 2026-11-30).
    PROBE_HISTORY = "probe_history"
    TELEMETRY_GAP = "telemetry_gap"
    CHANGE_EVENT = "change_event"
    AFFECTED_ENTITIES = "affected_entities"
    # Later steps (code investigation, memory, repair).
    COMMIT = "commit"
    DIFF = "diff"
    CODE_EXCERPT = "code_excerpt"
    SIMILAR_INCIDENT = "similar_incident"
    TEST_RESULT = "test_result"


INVESTIGATION_TRIGGERS = ("auto", "manual", "reinvestigate")
INVESTIGATION_STATUSES = ("queued", "running", "succeeded", "degraded", "failed", "cancelled")
STEP_STATUSES = ("running", "succeeded", "failed", "skipped")
COLLECTED_BY = ("collector", "followup", "code_investigator")
MAX_EVIDENCE_PAYLOAD_BYTES = 64 * 1024


def _in(values: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


class Investigation(UUIDPrimaryKey, Base):
    __tablename__ = "investigations"

    incident_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    trigger: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    model: Mapped[str | None] = mapped_column(Text)
    prompt_version: Mapped[str | None] = mapped_column(Text)
    langgraph_thread_id: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    stats: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(f"trigger IN {_in(INVESTIGATION_TRIGGERS)}", name="trigger_valid"),
        CheckConstraint(f"status IN {_in(INVESTIGATION_STATUSES)}", name="status_valid"),
        Index(None, "incident_id", "created_at"),
    )


class InvestigationStep(Base):
    """What an investigation did, in order. The live view (later) streams these rows."""

    __tablename__ = "investigation_steps"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    investigation_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("investigations.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    node: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    __table_args__ = (
        UniqueConstraint("investigation_id", "seq"),
        CheckConstraint(f"status IN {_in(STEP_STATUSES)}", name="status_valid"),
    )


class Evidence(UUIDPrimaryKey, Base):
    __tablename__ = "evidence"

    incident_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("incidents.id", ondelete="CASCADE"), nullable=False
    )
    investigation_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("investigations.id", ondelete="SET NULL")
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)  # E-<seq>, per incident
    kind: Mapped[str] = mapped_column(Text, nullable=False)
    entity_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("entities.id", ondelete="SET NULL")
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    payload: Mapped[Any] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    redactions: Mapped[dict[str, int]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    suspicious_content: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    collected_by: Mapped[str] = mapped_column(Text, nullable=False, server_default="collector")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("incident_id", "seq"),
        CheckConstraint("seq >= 1", name="seq_positive"),
        CheckConstraint(f"kind IN {_in(tuple(k.value for k in EvidenceKind))}", name="kind_valid"),
        CheckConstraint(f"collected_by IN {_in(COLLECTED_BY)}", name="collected_by_valid"),
        CheckConstraint("char_length(summary) BETWEEN 1 AND 500", name="summary_len"),
        # The app caps compact JSON at 64 KiB; Postgres prints jsonb with spaces after
        # ':' and ',', so the backstop allows half as much again.
        CheckConstraint(
            f"octet_length(payload::text) <= {MAX_EVIDENCE_PAYLOAD_BYTES * 3 // 2}",
            name="payload_size",
        ),
        Index(None, "investigation_id"),
    )

    @property
    def short_id(self) -> str:
        return f"E-{self.seq}"
