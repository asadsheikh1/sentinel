"""Log excerpts and error groups, shared by the service, container and host collectors."""

from collections import Counter
from datetime import datetime
from typing import Any

from sentinel.db.models import EvidenceKind
from sentinel.evidence.collectors.base import Clients, hhmm, source
from sentinel.evidence.context import EntityInfo, ErrorGroupInfo, InvestigationContext
from sentinel.evidence.models import EvidenceDraft
from sentinel.telemetry import LogLine, Selector

MAX_LINES = 100  # read from Loki
MAX_DISTINCT = 20  # distinct lines kept in the excerpt
MAX_GROUPS = 5  # error groups per entity
ERROR = 17  # OpenTelemetry severity number of ERROR
WARN = 13


def _origin(line: LogLine) -> str:
    labels = line.labels
    return (
        labels.get("service_name")
        or labels.get("container_name")
        or labels.get("systemd_unit")
        or labels.get("syslog_identifier")
        or ""
    )


def excerpt(lines: list[LogLine]) -> list[dict[str, Any]]:
    """Identical lines folded together, most frequent first: what to read first."""
    counts: Counter[tuple[str, str]] = Counter()
    first: dict[tuple[str, str], LogLine] = {}
    last: dict[tuple[str, str], datetime] = {}
    for line in sorted(lines, key=lambda x: x.ts):
        key = (_origin(line), line.line)
        counts[key] += 1
        first.setdefault(key, line)
        last[key] = line.ts
    out = []
    for key, n in counts.most_common(MAX_DISTINCT):
        line = first[key]
        out.append(
            {
                "line": line.line,
                "count": n,
                "first": line.ts.isoformat(),
                "last": last[key].isoformat(),
                "origin": key[0] or None,
                "severity": line.labels.get("severity_text"),
                "trace_id": line.trace_id,
            }
        )
    return out


async def log_evidence(
    clients: Clients,
    ctx: InvestigationContext,
    entity: EntityInfo,
    selector: Selector,
    *,
    min_severity: int = ERROR,
    label: str = "error log lines",
) -> list[EvidenceDraft]:
    result = await clients.loki.logs(
        selector, ctx.window, min_severity=min_severity, limit=MAX_LINES
    )
    if not result.lines:
        return []
    folded = excerpt(result.lines)
    top = folded[0]
    span = f"{hhmm(min(x.ts for x in result.lines))}-{hhmm(max(x.ts for x in result.lines))}"
    more = "+" if result.truncated else ""
    summary = (
        f"{entity.name}: {len(result.lines)}{more} {label} {span}, "
        f"{len(folded)} distinct; most frequent x{top['count']}: {top['line'][:120]}"
    )
    return [
        EvidenceDraft(
            kind=EvidenceKind.LOG_EXCERPT,
            summary=summary,
            source=source("loki", result.query, ctx.window, limit=MAX_LINES),
            payload={"lines": folded, "total_lines": len(result.lines)},
            entity_id=entity.id,
            truncated=result.truncated,
            redactions=result.redactions,
        )
    ]


def _window_count(group: ErrorGroupInfo, ctx: InvestigationContext) -> int:
    lo = int(ctx.window.start.timestamp() // 60)
    hi = int(ctx.window.end.timestamp() // 60)
    return sum(n for minute, n in group.minute_counts.items() if lo <= int(minute) <= hi)


def error_group_evidence(ctx: InvestigationContext, entity: EntityInfo) -> list[EvidenceDraft]:
    """Error groups of this entity (or, for a service, of that service name)."""
    groups = [
        g
        for g in ctx.error_groups
        if g.entity_id == entity.id
        or (entity.type.value == "service" and g.service_name == entity.name)
    ]
    ranked = sorted(groups, key=lambda g: (_window_count(g, ctx), g.last_seen), reverse=True)
    drafts = []
    for g in ranked[:MAX_GROUPS]:
        n = _window_count(g, ctx)
        new = g.first_seen >= ctx.window.start
        what = f"{g.exception_type}: {g.message}" if g.exception_type else g.message
        where = f" at {g.top_frame}" if g.top_frame else ""
        summary = (
            f"{entity.name}: {what[:150]}{where} x{n} in the window"
            f"{' (new, first seen ' + hhmm(g.first_seen) + ')' if new else ''}"
        )
        sample = dict(g.sample_log)
        drafts.append(
            EvidenceDraft(
                kind=EvidenceKind.ERROR_GROUP,
                summary=summary,
                source={
                    "store": "sentinel",
                    "table": "error_groups",
                    "id": str(g.id),
                    "scope": g.scope_key,
                },
                payload={
                    "exception_type": g.exception_type,
                    "message": g.message,
                    "top_frame": g.top_frame,
                    "first_seen": g.first_seen.isoformat(),
                    "last_seen": g.last_seen.isoformat(),
                    "count_in_window": n,
                    "total_count": g.total_count,
                    "new_in_window": new,
                    "per_minute": dict(sorted(g.minute_counts.items())),
                    "sample_trace_ids": g.sample_trace_ids[:5],
                    "sample": sample,
                },
                entity_id=entity.id,
            )
        )
    return drafts
