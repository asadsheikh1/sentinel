"""Investigations, investigation steps and evidence (Step 17).

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IF_ROLE = """
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') THEN
    {stmt}
  END IF;
END
$$;
"""

EVIDENCE_KINDS = (
    "log_excerpt", "error_group", "metric_series", "metric_comparison", "trace", "deployment",
    "probe_history", "telemetry_gap", "change_event", "affected_entities",
    "commit", "diff", "code_excerpt", "similar_incident", "test_result",
)  # fmt: skip
TRIGGERS = ("auto", "manual", "reinvestigate")
STATUSES = ("queued", "running", "succeeded", "degraded", "failed", "cancelled")
STEP_STATUSES = ("running", "succeeded", "failed", "skipped")
COLLECTED_BY = ("collector", "followup", "code_investigator")
EVENT_TYPES_BEFORE = (
    "opened", "signal_attached", "severity_changed", "status_changed", "deployment",
    "investigation_queued", "investigation_started", "hypothesis_added", "action_proposed",
    "action_approved", "action_executed", "comment", "feedback",
)  # fmt: skip
EVENT_TYPES = (
    *EVENT_TYPES_BEFORE[:7],
    "investigation_finished",
    *EVENT_TYPES_BEFORE[7:],
)  # same order as the model's


def _in(values: tuple[str, ...]) -> str:
    return "(" + ", ".join(f"'{v}'" for v in values) + ")"


def _event_types(values: tuple[str, ...]) -> None:
    op.drop_constraint("ck_incident_events_type_valid", "incident_events", type_="check")
    op.create_check_constraint(
        "ck_incident_events_type_valid", "incident_events", f"type IN {_in(values)}"
    )


def upgrade() -> None:
    _event_types(EVENT_TYPES)
    op.create_table(
        "investigations",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("incident_id", sa.UUID(), nullable=False),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("trigger", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("prompt_version", sa.Text(), nullable=True),
        sa.Column("langgraph_thread_id", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("stats", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(f"trigger IN {_in(TRIGGERS)}", name=op.f("ck_investigations_trigger_valid")),
        sa.CheckConstraint(f"status IN {_in(STATUSES)}", name=op.f("ck_investigations_status_valid")),
        sa.ForeignKeyConstraint(
            ["incident_id"], ["incidents.id"],
            name=op.f("fk_investigations_incident_id_incidents"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_investigations_job_id_jobs"), ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_investigations")),
    )  # fmt: skip
    op.create_index(
        "ix_investigations_incident_id_created_at", "investigations", ["incident_id", "created_at"]
    )

    op.create_table(
        "investigation_steps",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("investigation_id", sa.UUID(), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("node", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.CheckConstraint(f"status IN {_in(STEP_STATUSES)}", name=op.f("ck_investigation_steps_status_valid")),
        sa.ForeignKeyConstraint(
            ["investigation_id"], ["investigations.id"],
            name=op.f("fk_investigation_steps_investigation_id_investigations"), ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_investigation_steps")),
        sa.UniqueConstraint("investigation_id", "seq", name=op.f("uq_investigation_steps_investigation_id_seq")),
    )  # fmt: skip

    op.create_table(
        "evidence",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("incident_id", sa.UUID(), nullable=False),
        sa.Column("investigation_id", sa.UUID(), nullable=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.UUID(), nullable=True),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("source", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("truncated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("redactions", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("suspicious_content", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("collected_by", sa.Text(), server_default="collector", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("seq >= 1", name=op.f("ck_evidence_seq_positive")),
        sa.CheckConstraint(f"kind IN {_in(EVIDENCE_KINDS)}", name=op.f("ck_evidence_kind_valid")),
        sa.CheckConstraint(f"collected_by IN {_in(COLLECTED_BY)}", name=op.f("ck_evidence_collected_by_valid")),
        sa.CheckConstraint("char_length(summary) BETWEEN 1 AND 500", name=op.f("ck_evidence_summary_len")),
        sa.CheckConstraint("octet_length(payload::text) <= 98304", name=op.f("ck_evidence_payload_size")),
        sa.ForeignKeyConstraint(
            ["incident_id"], ["incidents.id"], name=op.f("fk_evidence_incident_id_incidents"), ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["investigation_id"], ["investigations.id"],
            name=op.f("fk_evidence_investigation_id_investigations"), ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["entity_id"], ["entities.id"], name=op.f("fk_evidence_entity_id_entities"), ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evidence")),
        sa.UniqueConstraint("incident_id", "seq", name=op.f("uq_evidence_incident_id_seq")),
    )  # fmt: skip
    op.create_index("ix_evidence_investigation_id", "evidence", ["investigation_id"])

    # Evidence is a snapshot: it never changes. The foreign keys that SET NULL on
    # delete (investigation, entity) are the only updates allowed.
    op.execute(
        """
        CREATE FUNCTION evidence_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
          IF (to_jsonb(NEW) - 'investigation_id' - 'entity_id')
             IS DISTINCT FROM (to_jsonb(OLD) - 'investigation_id' - 'entity_id') THEN
            RAISE EXCEPTION 'evidence is immutable';
          END IF;
          RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER evidence_no_update BEFORE UPDATE ON evidence "
        "FOR EACH ROW EXECUTE FUNCTION evidence_immutable()"
    )
    # The app adds evidence; removing it happens only with its incident (as the owner).
    op.execute(
        _IF_ROLE.format(
            role="sentinel_app",
            stmt="REVOKE UPDATE, DELETE, TRUNCATE ON evidence FROM sentinel_app;",
        )
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS evidence_no_update ON evidence")
    op.execute("DROP FUNCTION IF EXISTS evidence_immutable()")
    op.drop_table("evidence")
    op.drop_table("investigation_steps")
    op.drop_table("investigations")
    op.execute("DELETE FROM incident_events WHERE type = 'investigation_finished'")
    _event_types(EVENT_TYPES_BEFORE)
