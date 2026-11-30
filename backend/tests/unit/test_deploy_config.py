"""Static checks on deploy/compose files (no containers needed)."""

import re
from pathlib import Path
from typing import Any

import yaml

DEPLOY = Path(__file__).resolve().parents[3] / "deploy"
OBS = DEPLOY / "compose" / "compose.observability.yaml"
BUDGET_MIB = 2.5 * 1024


def _services() -> dict[str, Any]:
    """Services this file runs (`api` is only an overlay on compose.yaml)."""
    services = yaml.safe_load(OBS.read_text())["services"]
    return {name: svc for name, svc in services.items() if "image" in svc}


def _mib(limit: str) -> float:
    m = re.fullmatch(r"(\d+)([mg])", limit.lower())
    assert m, f"unparseable mem_limit {limit!r}"
    return int(m.group(1)) * (1024 if m.group(2) == "g" else 1)


def test_every_image_pinned_by_tag_and_digest() -> None:
    for name, svc in _services().items():
        if svc["image"].startswith("localhost/sentinel-"):  # built here from our Containerfile
            continue
        assert re.fullmatch(r"docker\.io/[\w./-]+:[\w.-]+@sha256:[0-9a-f]{64}", svc["image"]), name


def test_memory_limits_within_budget() -> None:
    services = _services()
    assert all("mem_limit" in s for s in services.values())
    total = sum(_mib(s["mem_limit"]) for s in services.values())
    assert total <= BUDGET_MIB, f"{total} MiB > {BUDGET_MIB} MiB"


def test_jaeger_gc_soft_limit_is_below_its_container_limit() -> None:
    jaeger = _services()["jaeger"]
    soft = re.fullmatch(r"(\d+)MiB", jaeger["environment"]["GOMEMLIMIT"])
    assert soft, "GOMEMLIMIT must be set in MiB"
    assert int(soft.group(1)) <= 0.8 * _mib(jaeger["mem_limit"])


def test_ports_bound_to_localhost_only() -> None:
    for name, svc in _services().items():
        for port in svc.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port} publicly"


def test_retention_matches_plan() -> None:
    services = _services()
    assert "--storage.tsdb.retention.time=15d" in services["prometheus"]["command"]
    assert "--web.enable-otlp-receiver" in services["prometheus"]["command"]
    loki = yaml.safe_load((DEPLOY / "loki" / "loki.yaml").read_text())
    assert loki["limits_config"]["retention_period"] == "168h"
    assert loki["compactor"]["retention_enabled"] is True
    jaeger = yaml.safe_load((DEPLOY / "jaeger" / "config.yaml").read_text())
    badger = jaeger["extensions"]["jaeger_storage"]["backends"]["badger_main"]["badger"]
    assert badger["ttl"]["spans"] == "48h"
    assert badger["ephemeral"] is False


def test_prometheus_otlp_name_translation_is_pinned() -> None:
    prom = yaml.safe_load((DEPLOY / "prometheus" / "prometheus.yml").read_text())
    assert prom["otlp"]["translation_strategy"] == "UnderscoreEscapingWithSuffixes"
    assert "sentinel.integration.id" in prom["otlp"]["promote_resource_attributes"]


def test_traces_are_sampled_only_on_the_way_to_the_store() -> None:
    """Counting and the service graph see every span; Jaeger gets errors plus 10%."""
    gateway = yaml.safe_load((DEPLOY / "otel" / "gateway.yaml").read_text())
    pipelines = gateway["service"]["pipelines"]
    assert set(pipelines["traces"]["exporters"]) == {"forward", "count", "servicegraph"}
    assert "tail_sampling" not in pipelines["traces"]["processors"]
    store = pipelines["traces/store"]
    assert store["receivers"] == ["forward"]
    assert store["processors"][0] == "tail_sampling"
    assert store["exporters"] == ["otlp_http/jaeger"]
    policies = {p["name"]: p for p in gateway["processors"]["tail_sampling"]["policies"]}
    assert policies["errors"]["status_code"]["status_codes"] == ["ERROR"]
    assert policies["ten-percent"]["probabilistic"]["sampling_percentage"] == 10
