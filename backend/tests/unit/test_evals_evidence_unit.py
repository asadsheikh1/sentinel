"""Evidence coverage scoring in the evaluation harness, on synthetic API answers."""

import json
from pathlib import Path
from typing import Any

from sentinel.evals import evidence, results


def _incident(ref: str = "INC-1") -> dict[str, Any]:
    return {"id": f"id-{ref}", "ref": ref, "detected_at": "2026-11-30T12:00:00+00:00"}


def _investigations(
    status: str = "succeeded", ok: int = 4, failed: int = 1
) -> list[dict[str, Any]]:
    runs = [{"collector": "service", "ok": True}] * ok + [
        {"collector": "host", "ok": False}
    ] * failed
    return [
        {
            "status": status,
            "finished_at": "2026-11-30T12:02:30+00:00",
            "steps": [
                {"node": "load_context", "data": {}},
                {"node": "collect_evidence", "data": {"collectors": runs}},
            ],
        }
    ]


def _evidence(*kinds: str) -> list[dict[str, Any]]:
    return [{"kind": k} for k in kinds]


def test_an_observation_reads_kinds_collectors_and_timing() -> None:
    o = evidence.observation(
        _incident(), _investigations(), _evidence("trace", "trace", "deployment")
    )
    assert o.kinds == {"trace": 2, "deployment": 1}
    assert (o.collectors_ok, o.collectors) == (4, 5)
    assert o.seconds_to_evidence == 150.0
    unfinished = evidence.observation(_incident(), [], [])
    assert unfinished.status is None
    assert unfinished.seconds_to_evidence is None


def test_coverage_is_the_share_of_required_kinds_any_matching_incident_has() -> None:
    a = evidence.observation(_incident("INC-1"), _investigations(), _evidence("deployment"))
    b = evidence.observation(_incident("INC-2"), _investigations(), _evidence("error_group"))
    s = evidence.score_evidence(["deployment", "error_group", "metric_comparison"], [a, b])
    assert s.present == ["deployment", "error_group"]
    assert s.missing == ["metric_comparison"]
    assert s.coverage == 0.6667
    assert (s.incidents, s.investigated) == (2, 2)


def test_no_requirement_means_no_coverage_score() -> None:
    s = evidence.score_evidence([], [])
    assert s.coverage is None
    assert s.missing == []


def test_saved_evidence_is_reproducible(tmp_path: Path) -> None:
    bundle = {"scenario": "S01", "incidents": [{"evidence": _evidence("trace")}]}
    evidence.save(tmp_path / "a.json.gz", bundle)
    evidence.save(tmp_path / "b.json.gz", bundle)
    assert (tmp_path / "a.json.gz").read_bytes() == (tmp_path / "b.json.gz").read_bytes()
    assert evidence.load(tmp_path / "a.json.gz") == bundle


def _record(scenario: str, required: list[str], kinds: list[str]) -> dict[str, Any]:
    obs = evidence.observation(_incident(f"INC-{scenario}"), _investigations(), _evidence(*kinds))
    score = evidence.score_evidence(required, [obs])
    return {
        "scenario": scenario,
        "repeat": 1,
        "kind": "positive",
        "fault_start": "2026-11-30T12:00:00+00:00",
        "incidents": [],
        "signals": [],
        "score": {
            "scenario": scenario,
            "repeat": 1,
            "kind": "positive",
            "valid": True,
            "expect_incident": True,
            "detected": True,
            "ttd_s": 100.0,
            "true_positives": 1,
            "false_positives": 0,
            "outside_environment": 0,
            "grouping_correct": True,
            "origin_correct": None,
            "gap_correct": None,
            "no_service_incident_ok": None,
            "observed_hours": 0.1,
        },
        "evidence": evidence.as_record(score, None, [obs]),
    }


def test_the_suite_summary_and_report_show_coverage(tmp_path: Path) -> None:
    records = [
        _record("S01", ["deployment", "error_group"], ["deployment", "error_group"]),
        _record("S13", ["metric_series", "log_excerpt"], ["metric_series"]),
        _record("S08", [], []),
    ]
    summary = evidence.summarise(records)
    assert summary["runs_requiring_evidence"] == 2
    assert summary["mean_coverage"] == 0.75
    assert summary["runs_fully_covered"] == 1
    assert summary["per_kind"]["log_excerpt"] == {"required_in": 1, "present_in": 0}
    assert summary["collector_success_rate"] == 0.8
    assert summary["seconds_to_evidence"]["median"] == 150.0

    (tmp_path / "config.json").write_text(json.dumps({"git_sha": "abc", "scenarios": []}))
    (tmp_path / "per_run.jsonl").write_text("\n".join(json.dumps(r) for r in records) + "\n")
    out = results.build_metrics(tmp_path)
    assert out["evidence"]["mean_coverage"] == 0.75
    report = (tmp_path / "report.md").read_text()
    assert "## Evidence (Step 17)" in report
    assert "| S13 | 1 | log_excerpt, metric_series | log_excerpt |" in report
