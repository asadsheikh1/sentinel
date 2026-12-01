"""A fake Prometheus, Loki and Jaeger behind one httpx transport, for collector tests.

Responses are chosen by substring rules on the query (first match wins), so a test
states only what it cares about; anything else gets an empty, valid answer.
``fail`` makes every request to a store answer 500.
"""

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import httpx

from sentinel.evidence.collectors.base import Clients
from sentinel.telemetry import JaegerClient, Limits, LokiClient, PrometheusClient

Point = tuple[datetime, float]


def matrix(labels: dict[str, str], points: list[Point]) -> dict[str, Any]:
    return {"metric": labels, "values": [[t.timestamp(), str(v)] for t, v in points]}


def stream(labels: dict[str, str], lines: list[tuple[datetime, str]]) -> dict[str, Any]:
    return {
        "stream": labels,
        "values": [[str(int(t.timestamp() * 1e9)), line] for t, line in lines],
    }


@dataclass
class FakeSpan:
    span_id: str
    parent: str | None
    service: str
    name: str
    start: datetime
    duration_ms: float
    error: bool = False
    message: str | None = None


def otlp(trace_id: str, spans: list[FakeSpan]) -> list[dict[str, Any]]:
    """One resourceSpans entry per span (Jaeger groups by resource; this is equivalent)."""
    out = []
    for s in spans:
        start = int(s.start.timestamp() * 1e9)
        raw: dict[str, Any] = {
            "traceId": trace_id,
            "spanId": s.span_id,
            "name": s.name,
            "startTimeUnixNano": str(start),
            "endTimeUnixNano": str(start + int(s.duration_ms * 1e6)),
            "status": {"code": 2, "message": s.message} if s.error else {},
        }
        if s.parent:
            raw["parentSpanId"] = s.parent
        out.append(
            {
                "resource": {
                    "attributes": [{"key": "service.name", "value": {"stringValue": s.service}}]
                },
                "scopeSpans": [{"spans": [raw]}],
            }
        )
    return out


@dataclass
class FakeStores:
    prometheus: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    loki: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    # (service, errors_only) -> resourceSpans
    jaeger: dict[tuple[str, bool], list[dict[str, Any]]] = field(default_factory=dict)
    fail: set[str] = field(default_factory=set)  # "prometheus", "loki", "jaeger"
    queries: list[str] = field(default_factory=list)

    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        params = request.url.params
        store = (
            "prometheus" if path.startswith("/api/v1/")
            else "loki" if path.startswith("/loki/")
            else "jaeger"
        )  # fmt: skip
        if store in self.fail:
            return httpx.Response(500, text="boom")
        if store == "prometheus":
            q = params["query"]
            self.queries.append(q)
            result = next((r for sub, r in self.prometheus if sub in q), [])
            body: Any = {"status": "success", "data": {"resultType": "matrix", "result": result}}
        elif store == "loki":
            q = params["query"]
            self.queries.append(q)
            result = next((r for sub, r in self.loki if sub in q), [])
            body = {"status": "success", "data": {"resultType": "streams", "result": result}}
        else:
            key = (params.get("query.service_name", ""), "query.attributes" in params)
            self.queries.append(f"jaeger {key}")
            spans = self.jaeger.get(key)
            if not spans:
                return httpx.Response(404, json={"error": {"message": "trace not found"}})
            body = {"result": {"resourceSpans": spans}}
        return httpx.Response(200, content=json.dumps(body).encode(),
                              headers={"content-type": "application/json"})  # fmt: skip

    def clients(self) -> Clients:
        transport = httpx.MockTransport(self.handle)
        limits = Limits()
        return Clients(
            prometheus=PrometheusClient("http://prom", limits, transport=transport),
            loki=LokiClient("http://loki", limits, transport=transport),
            jaeger=JaegerClient("http://jaeger", limits, transport=transport),
        )
