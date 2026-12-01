"""Shared pieces for collectors: the telemetry clients, series helpers, formatting."""

import math
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sentinel.db.models import EvidenceKind
from sentinel.evidence.comparison import compare
from sentinel.evidence.context import EntityInfo, InvestigationContext
from sentinel.evidence.models import EvidenceDraft
from sentinel.telemetry import (
    JaegerClient,
    LokiClient,
    MetricResult,
    PrometheusClient,
    Selector,
    Template,
    TimeRange,
    Trace,
)

MAX_POINTS_KEPT = 120  # per series, in the stored payload


@dataclass
class Clients:
    prometheus: PrometheusClient
    loki: LokiClient
    jaeger: JaegerClient


@dataclass
class Shared:
    """What one collector found that another (the affected-entity analysis) uses."""

    traces: dict[str, list[Trace]] = field(default_factory=dict)  # by service


def hhmm(t: datetime) -> str:
    return t.strftime("%H:%M")


def fmt(value: float, unit: str) -> str:
    if not math.isfinite(value):
        return "n/a"
    if unit == "ratio":
        return f"{value * 100:.1f}%"
    if unit == "s":
        return f"{value * 1000:.0f} ms" if value < 1 else f"{value:.2f} s"
    if unit == "bytes":
        for suffix in ("B", "KiB", "MiB", "GiB", "TiB"):
            if abs(value) < 1024:
                return f"{value:.0f} {suffix}"
            value /= 1024
        return f"{value:.0f} PiB"
    if unit == "req/s":
        return f"{value:.2f} req/s"
    return f"{value:.3g}"


def source(store: str, query: str, window: TimeRange, **extra: Any) -> dict[str, Any]:
    return {
        "store": store,
        "query": query,
        "start": window.start.isoformat(),
        "end": window.end.isoformat(),
        **extra,
    }


def service_selector(entity: EntityInfo) -> Selector:
    return Selector(service=entity.name, namespace=entity.namespace)


def thin(points: list[tuple[datetime, float]], keep: int = MAX_POINTS_KEPT) -> list[list[Any]]:
    """At most ``keep`` points, evenly spaced, as [iso time, value] pairs."""
    finite = [(t, v) for t, v in points if math.isfinite(v)]
    step = max(1, math.ceil(len(finite) / keep))
    return [[t.isoformat(), round(v, 6)] for t, v in finite[::step]]


def peak(points: list[tuple[datetime, float]]) -> tuple[datetime, float] | None:
    finite = [(t, v) for t, v in points if math.isfinite(v)]
    return max(finite, key=lambda p: p[1]) if finite else None


async def metric_evidence(
    clients: Clients,
    ctx: InvestigationContext,
    entity: EntityInfo,
    selector: Selector,
    template: Template,
    *,
    label: str,
    unit: str,
    metric: str | None = None,
    series_label: str | None = None,
    compare_with_pivot: bool = True,
) -> list[EvidenceDraft]:
    """A metric over the window (``metric_series``), and, when both sides have data,
    its before/after comparison around the pivot (``metric_comparison``)."""
    result: MetricResult = await clients.prometheus.range(
        template, selector, ctx.window, metric=metric
    )
    series = [s for s in result.series if any(math.isfinite(v) for _, v in s.points)]
    if not series:
        return []
    src = source("prometheus", result.query, ctx.window, step_s=result.step_s)
    drafts: list[EvidenceDraft] = []
    payload_series = []
    peaks = []
    for s in series:
        name = s.labels.get(series_label, "") if series_label else ""
        top = peak(s.points)
        if top:
            peaks.append((top[1], top[0], name))
        payload_series.append({"labels": s.labels, "points": thin(s.points)})
    hi = max(peaks, key=lambda p: p[0]) if peaks else None
    where = f" ({hi[2]})" if hi and hi[2] else ""
    summary = (
        f"{entity.name} {label}: peak {fmt(hi[0], unit)}{where} at {hhmm(hi[1])}" if hi else ""
    )
    if len(series) > 1:
        summary += f", {len(series)} series"
    drafts.append(
        EvidenceDraft(
            kind=EvidenceKind.METRIC_SERIES,
            summary=summary,
            source=src,
            payload={"metric": label, "unit": unit, "series": payload_series},
            entity_id=entity.id,
            truncated=result.truncated,
        )
    )
    if not compare_with_pivot:
        return drafts
    for s in series[:3]:
        c = compare(s.points, ctx.pivot)
        if c is None:
            continue
        name = s.labels.get(series_label, "") if series_label else ""
        what = f"{entity.name} {label}{f' ({name})' if name else ''}"
        pivot_name = "the deployment" if ctx.pivot != ctx.started_at else "the incident start"
        medians = f"median {fmt(c.before.median, unit)} → {fmt(c.after.median, unit)}"
        if c.shifted:
            pct = f" ({c.change * 100:+.0f}%)" if c.change is not None else ""
            text = f"{what} {c.direction} after {pivot_name}: {medians}{pct}, p={c.p_value:.2g}"
        elif c.large:
            text = (
                f"{what} changed after {pivot_name} ({medians}) but not clearly: "
                f"p={c.p_value:.2g} with {c.before.n} points before, {c.after.n} after"
            )
        else:
            text = f"{what} unchanged across {pivot_name}: {medians}"
        drafts.append(
            EvidenceDraft(
                kind=EvidenceKind.METRIC_COMPARISON,
                summary=text,
                source={**src, "pivot": c.pivot.isoformat(), "pivot_is": pivot_name},
                payload={"metric": label, "unit": unit, "labels": s.labels, **c.as_dict()},
                entity_id=entity.id,
            )
        )
    return drafts
