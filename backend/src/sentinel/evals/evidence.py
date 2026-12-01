"""Evidence coverage (Step 17): did each scenario's incident get the evidence it needs?

Each scenario's ground truth lists the evidence kinds an analysis needs
(``evidence_kinds``). A run covers a kind when any of its matching incidents (in
the environment, involving an expected entity) has evidence of that kind. The
harness reads evidence through the API, like any client, and saves it next to the
telemetry fixtures, so later steps can replay the analysis without the stack.
"""

import gzip
import json
import statistics
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any


@dataclass
class InvestigationObs:
    incident_id: str
    incident_ref: str
    status: str | None  # None: no investigation finished in time
    detected_at: datetime
    finished_at: datetime | None
    kinds: dict[str, int] = field(default_factory=dict)
    collectors_ok: int = 0
    collectors: int = 0

    @property
    def seconds_to_evidence(self) -> float | None:
        if self.finished_at is None:
            return None
        return round((self.finished_at - self.detected_at).total_seconds(), 1)


@dataclass
class EvidenceScore:
    required: list[str]
    present: list[str]
    missing: list[str]
    coverage: float | None  # None: the scenario requires nothing (negatives, S15, S16)
    incidents: int
    investigated: int
    collectors_ok: int
    collectors: int
    seconds_to_evidence: list[float]


def score_evidence(required: Sequence[str], observed: Sequence[InvestigationObs]) -> EvidenceScore:
    present = sorted({k for o in observed for k, n in o.kinds.items() if n})
    need = sorted(set(required))
    missing = [k for k in need if k not in present]
    return EvidenceScore(
        required=need,
        present=present,
        missing=missing,
        coverage=round((len(need) - len(missing)) / len(need), 4) if need else None,
        incidents=len(observed),
        investigated=sum(1 for o in observed if o.status == "succeeded"),
        collectors_ok=sum(o.collectors_ok for o in observed),
        collectors=sum(o.collectors for o in observed),
        seconds_to_evidence=sorted(s for o in observed if (s := o.seconds_to_evidence) is not None),
    )


def observation(
    incident: dict[str, Any], investigations: list[dict[str, Any]], evidence: list[dict[str, Any]]
) -> InvestigationObs:
    """From the API's incident, its investigations (newest first) and its evidence."""
    latest = investigations[0] if investigations else None
    finished = latest.get("finished_at") if latest else None
    runs = [
        run
        for inv in investigations[:1]
        for step in inv.get("steps", [])
        if step["node"] == "collect_evidence"
        for run in step.get("data", {}).get("collectors", [])
    ]
    kinds: dict[str, int] = {}
    for e in evidence:
        kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
    return InvestigationObs(
        incident_id=str(incident["id"]),
        incident_ref=str(incident["ref"]),
        status=latest["status"] if latest else None,
        detected_at=datetime.fromisoformat(incident["detected_at"]),
        finished_at=datetime.fromisoformat(finished) if finished else None,
        kinds=kinds,
        collectors_ok=sum(1 for r in runs if r.get("ok")),
        collectors=len(runs),
    )


def save(path: Path, bundle: dict[str, Any]) -> None:
    """Gzip-compressed with reproducible bytes, like the telemetry fixtures."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(bundle, indent=1, sort_keys=True, default=str)
    path.write_bytes(gzip.compress(text.encode(), mtime=0))


def load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(gzip.decompress(path.read_bytes()))
    return data


def summarise(records: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Across runs that recorded evidence: coverage, per kind, collectors, time to evidence."""
    scored = [r["evidence"] for r in records if r.get("evidence")]
    needing = [s for s in scored if s.get("coverage") is not None]
    kinds = sorted({k for s in needing for k in s["required"]})
    per_kind = {
        k: {
            "required_in": sum(1 for s in needing if k in s["required"]),
            "present_in": sum(1 for s in needing if k in s["required"] and k in s["present"]),
        }
        for k in kinds
    }
    ok = sum(s["collectors_ok"] for s in scored)
    total = sum(s["collectors"] for s in scored)
    times = [t for s in scored for t in s["seconds_to_evidence"]]
    return {
        "runs": len(scored),
        "runs_requiring_evidence": len(needing),
        "mean_coverage": round(statistics.mean(s["coverage"] for s in needing), 4)
        if needing
        else None,
        "runs_fully_covered": sum(1 for s in needing if not s["missing"]),
        "per_kind": per_kind,
        "incidents": sum(s["incidents"] for s in scored),
        "incidents_investigated": sum(s["investigated"] for s in scored),
        "collector_success_rate": round(ok / total, 4) if total else None,
        "collector_runs": total,
        "seconds_to_evidence": {
            "median": round(statistics.median(times), 1) if times else None,
            "max": max(times) if times else None,
        },
    }


def as_record(
    score: EvidenceScore, path: str | None, detail: list[InvestigationObs]
) -> dict[str, Any]:
    return {
        **asdict(score),
        "path": path,
        "incidents_detail": [
            {
                "ref": o.incident_ref,
                "status": o.status,
                "kinds": o.kinds,
                "seconds_to_evidence": o.seconds_to_evidence,
            }
            for o in detail
        ],
    }
