"""One collector per entity type: what to look at for a service, host, container, endpoint."""

from sentinel.evidence.collectors.base import Clients, Shared, metric_evidence, service_selector
from sentinel.evidence.collectors.logs import WARN, error_group_evidence, log_evidence
from sentinel.evidence.collectors.traces import trace_evidence
from sentinel.evidence.context import EntityInfo, InvestigationContext
from sentinel.evidence.models import EvidenceDraft
from sentinel.telemetry import Selector, Template


async def service(
    clients: Clients, ctx: InvestigationContext, entity: EntityInfo, shared: Shared
) -> list[EvidenceDraft]:
    """Error groups, error logs, RED metrics (with before/after), traces."""
    sel = service_selector(entity)
    drafts = error_group_evidence(ctx, entity)
    drafts += await log_evidence(clients, ctx, entity, sel)
    for template, label, unit in (
        (Template.ERROR_RATIO, "5xx ratio", "ratio"),
        (Template.LATENCY_P95, "p95 latency", "s"),
        (Template.REQUEST_RATE, "request rate", "req/s"),
    ):
        drafts += await metric_evidence(clients, ctx, entity, sel, template, label=label, unit=unit)
    drafts += await trace_evidence(clients, ctx, entity, shared)
    return drafts


async def host(
    clients: Clients, ctx: InvestigationContext, entity: EntityInfo, shared: Shared
) -> list[EvidenceDraft]:
    """CPU, memory, filesystems, busiest processes, warning-and-worse logs, error groups."""
    sel = Selector(host=entity.key)
    drafts: list[EvidenceDraft] = []
    for metric, label, unit, by in (
        ("host:cpu_busy:ratio5m", "CPU busy", "ratio", None),
        ("host:memory_available:ratio", "memory available", "ratio", None),
        ("host:filesystem_used:ratio", "filesystem used", "ratio", "mountpoint"),
    ):
        drafts += await metric_evidence(
            clients,
            ctx,
            entity,
            sel,
            Template.SERIES,
            metric=metric,
            label=label,
            unit=unit,
            series_label=by,
        )
    for template, label, unit in (
        (Template.PROCESS_CPU, "busiest processes (CPU s/s)", ""),
        (Template.PROCESS_MEMORY, "largest processes (memory)", "bytes"),
    ):
        drafts += await metric_evidence(
            clients,
            ctx,
            entity,
            sel,
            template,
            label=label,
            unit=unit,
            series_label="process_executable_name",
            compare_with_pivot=False,
        )
    drafts += await log_evidence(
        clients, ctx, entity, sel, min_severity=WARN, label="warning-or-worse log lines"
    )
    drafts += error_group_evidence(ctx, entity)
    return drafts


async def container(
    clients: Clients, ctx: InvestigationContext, entity: EntityInfo, shared: Shared
) -> list[EvidenceDraft]:
    """Restarts, memory, error logs and error groups of one container."""
    sel = (
        Selector(host=entity.host, container=entity.name)
        if entity.host
        else Selector(container=entity.name)
    )
    drafts = await metric_evidence(
        clients,
        ctx,
        entity,
        sel,
        Template.CONTAINER_RESTARTS,
        label="restarts (10 min)",
        unit="",
        compare_with_pivot=False,
    )
    drafts += await metric_evidence(
        clients,
        ctx,
        entity,
        sel,
        Template.SERIES,
        metric="container_memory_usage_total_bytes",
        label="memory used",
        unit="bytes",
    )
    drafts += await log_evidence(clients, ctx, entity, sel)
    drafts += error_group_evidence(ctx, entity)
    return drafts
