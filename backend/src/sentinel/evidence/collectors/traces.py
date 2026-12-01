"""Trace evidence: where errors start, and where the time goes."""

from collections import defaultdict
from typing import Any

from sentinel.db.models import EvidenceKind
from sentinel.evidence.collectors.base import Clients, Shared, source
from sentinel.evidence.context import EntityInfo, InvestigationContext
from sentinel.evidence.models import EvidenceDraft
from sentinel.telemetry import Span, Trace

MAX_TRACES = 5
MAX_SPANS_LISTED = 8


def error_origin(trace: Trace) -> Span | None:
    """The deepest error span: the one with no erroring child. Where the error began."""
    errors = [s for s in trace.spans if s.error]
    if not errors:
        return None
    parents_with_error_child = {s.parent_span_id for s in errors if s.parent_span_id}
    leaves = [s for s in errors if s.span_id not in parents_with_error_child]
    return min(leaves or errors, key=lambda s: s.start)


def _self_time(trace: Trace) -> dict[str, float]:
    """Milliseconds per span spent in the span itself, not in its children."""
    children: dict[str, float] = defaultdict(float)
    for s in trace.spans:
        if s.parent_span_id:
            children[s.parent_span_id] += s.duration_ms
    return {s.span_id: max(0.0, s.duration_ms - children.get(s.span_id, 0.0)) for s in trace.spans}


def describe(trace: Trace) -> dict[str, Any]:
    root = trace.root
    origin = error_origin(trace)
    self_ms = _self_time(trace)
    by_op: dict[tuple[str, str], dict[str, float]] = defaultdict(lambda: {"count": 0, "ms": 0.0})
    for s in trace.spans:
        op = by_op[(s.service, s.name)]
        op["count"] += 1
        op["ms"] += self_ms[s.span_id]
    hot = sorted(by_op.items(), key=lambda kv: kv[1]["ms"], reverse=True)[:MAX_SPANS_LISTED]
    return {
        "trace_id": trace.trace_id,
        "root": f"{root.service} {root.name}" if root else None,
        "duration_ms": round(root.duration_ms, 1) if root else None,
        "spans": len(trace.spans),
        "services": trace.services,
        "error": trace.has_error,
        "error_origin": (
            {"service": origin.service, "span": origin.name, "status": origin.status_message}
            if origin
            else None
        ),
        "hot_operations": [
            {
                "service": svc,
                "operation": name,
                "count": int(v["count"]),
                "self_ms": round(v["ms"], 1),
            }
            for (svc, name), v in hot
        ],
    }


async def trace_evidence(
    clients: Clients, ctx: InvestigationContext, entity: EntityInfo, shared: Shared
) -> list[EvidenceDraft]:
    """Error traces through the service; if there are none, its slowest recent traces."""
    errors = await clients.jaeger.find(entity.name, ctx.window, errors_only=True, limit=MAX_TRACES)
    traces = errors.traces
    mode = "error"
    if not traces:
        recent = await clients.jaeger.find(entity.name, ctx.window, limit=MAX_TRACES * 2)
        traces = sorted(
            recent.traces, key=lambda t: t.root.duration_ms if t.root else 0.0, reverse=True
        )[:MAX_TRACES]
        mode = "slowest"
    if not traces:
        return []
    shared.traces.setdefault(entity.name, []).extend(traces)
    described = [describe(t) for t in traces]
    if mode == "error":
        origins = [d["error_origin"] for d in described if d["error_origin"]]
        top: dict[str, int] = defaultdict(int)
        for o in origins:
            top[f"{o['service']} {o['span']}"] += 1
        where, n = max(top.items(), key=lambda kv: kv[1]) if top else ("unknown", 0)
        summary = (
            f"{entity.name}: {len(traces)} error traces; the error starts in {where} "
            f"in {n} of {len(traces)}"
        )
    else:
        d = described[0]
        hot = d["hot_operations"][0] if d["hot_operations"] else None
        hot_text = (
            f"; most time in {hot['service']} {hot['operation']} "
            f"(x{hot['count']}, {hot['self_ms']:.0f} ms)"
            if hot
            else ""
        )
        summary = (
            f"{entity.name}: no error traces; slowest of {len(traces)} recent traces "
            f"{d['duration_ms']} ms, {d['spans']} spans{hot_text}"
        )
    return [
        EvidenceDraft(
            kind=EvidenceKind.TRACE,
            summary=summary,
            source=source(
                "jaeger",
                f"service={entity.name} errors_only={mode == 'error'}",
                ctx.window,
                limit=MAX_TRACES,
            ),
            payload={"mode": mode, "traces": described},
            entity_id=entity.id,
        )
    ]
