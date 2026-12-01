"""Application configuration.

All settings come from environment variables prefixed with ``SENTINEL_`` (or a
local ``.env`` file in development). Secrets use :class:`pydantic.SecretStr` so
they are never printed in logs or reprs.
"""

from enum import StrEnum
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Environment(StrEnum):
    DEV = "dev"
    TEST = "test"
    PROD = "prod"


LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]

# Insecure placeholder so dev/test work out of the box; rejected in prod.
_DEV_SECRET_KEY = "dev-only-insecure-secret-key-change-me-0000"  # noqa: S105
_DEV_INTERNAL_SECRET = "dev-only-internal-auth-secret-change-me-00"  # noqa: S105
_DEV_GITHUB_SECRET = "dev-only-github-webhook-secret"  # noqa: S105


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SENTINEL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Environment = Environment.DEV
    log_level: LogLevel = "INFO"
    log_json: bool = True

    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)

    # Database. URLs are secret because they contain passwords.
    # The app connects as `sentinel_app` (DML only, cannot UPDATE/DELETE audit_log).
    database_url: SecretStr = SecretStr(
        "postgresql+asyncpg://sentinel_app:sentinel-app-dev-only@localhost:5432/sentinel"
    )
    # Migrations connect as `sentinel_migrator` (owns the schema). Falls back to
    # `database_url` when unset (e.g. a throwaway test database).
    migration_database_url: SecretStr | None = SecretStr(
        "postgresql+asyncpg://sentinel_migrator:sentinel-migrator-dev-only@localhost:5432/sentinel"
    )
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=5, ge=0, le=50)
    db_statement_timeout_ms: int = Field(default=30_000, ge=100)
    db_echo: bool = False

    # Security. `secret_key` is the server-side pepper for session tokens, API
    # keys, invite tokens and CSRF tokens. It MUST be set (>= 32 chars) in prod.
    secret_key: SecretStr = SecretStr(_DEV_SECRET_KEY)
    # False only for plain-http local dev (Safari drops Secure cookies on http://localhost).
    cookie_secure: bool = True
    session_idle_timeout_minutes: int = Field(default=12 * 60, ge=5)
    session_absolute_timeout_days: int = Field(default=7, ge=1, le=30)
    login_rate_limit_per_minute: int = Field(default=5, ge=1)
    lockout_threshold: int = Field(default=5, ge=1)
    lockout_minutes: int = Field(default=15, ge=1)
    invite_ttl_hours: int = Field(default=72, ge=1)
    password_min_length: int = Field(default=12, ge=8)

    # Ingestion gateway. Caddy proves itself to /internal/ingest-auth with this secret.
    internal_auth_secret: SecretStr = SecretStr(_DEV_INTERNAL_SECRET)
    ingest_default_rate_limit_per_min: int = Field(default=600, ge=1)
    ingest_auth_cache_ttl_s: float = Field(default=15.0, ge=0, le=30)

    # Integration health. Stale after 270 s + one 30 s evaluation = within 5 minutes.
    background_jobs_enabled: bool = True
    integration_flush_interval_s: float = Field(default=30.0, gt=0)
    integration_stale_after_s: float = Field(default=270.0, gt=0)
    integration_max_series: int = Field(default=5000, ge=1)
    entity_discovery_interval_s: float = Field(default=60.0, gt=0)
    dependency_discovery_interval_s: float = Field(default=120.0, gt=0)  # from traces
    prometheus_url: str = "http://127.0.0.1:9090"

    # SENTINEL Agent. The public ingest URL agents send to and download their
    # config and installer from (Caddy). `agent_dir` holds agent/ (templates,
    # installer); unset means the repository's agent/ directory.
    agent_public_endpoint: str = Field(
        default="http://127.0.0.1:4319", pattern=r"^https?://[A-Za-z0-9.:\[\]-]+(:[0-9]+)?$"
    )
    agent_dir: str | None = None

    # External health checks. The API provisions the prober's ingest token into
    # `prober_token_file` (a volume only the prober reads). The prober reaches
    # SENTINEL only through the ingest endpoint.
    prober_token_file: str | None = None
    prober_endpoint: str = "http://ingest.sentinel.internal:4319"
    prober_concurrency: int = Field(default=10, ge=1, le=50)
    prober_config_refresh_s: float = Field(default=30.0, gt=0)
    # "The prober is alive", sent between check runs. Must stay below the
    # integration stale threshold (`integration_stale_after_s`).
    prober_heartbeat_s: float = Field(default=15.0, gt=0)
    # Development only: exact host names the guard lets through although they
    # resolve to private addresses (the demo shop on this machine). Refused in prod.
    prober_allow_hosts: Annotated[list[str], NoDecode] = Field(default_factory=list)
    health_check_min_interval_s: int = Field(default=30, ge=5)
    health_check_max: int = Field(default=50, ge=1, le=1000)
    probe_state_interval_s: float = Field(default=15.0, gt=0)

    # Detection and change ingestion.
    # The API provisions Alertmanager's API key (scope alerts:write) into this file.
    alertmanager_key_file: str | None = None
    alertmanager_url: str = "http://127.0.0.1:9093"  # read-only: active alerts
    alert_reconcile_interval_s: float = Field(default=60.0, gt=0)
    # Shared secret of the GitHub webhook (HMAC-SHA256). Unset: the endpoint is off.
    github_webhook_secret: SecretStr | None = None
    gap_interval_s: float = Field(default=30.0, gt=0)
    # Log error grouping (Step 11): Loki is read up to `lag` behind now, so lines
    # that arrive a little late are still counted once.
    error_poll_interval_s: float = Field(default=30.0, gt=0)
    error_poll_lag_s: float = Field(default=20.0, ge=0)
    error_poll_lookback_s: float = Field(default=900.0, gt=0)  # the first pass only
    # Lines carry whole stack traces (up to 16 KB): keep a page well under Loki's
    # response limits. 20 pages x 500 = 10,000 error lines per query per pass.
    error_poll_page_size: int = Field(default=500, ge=10, le=5000)
    error_poll_max_pages: int = Field(default=20, ge=1, le=100)
    error_group_quiet_s: float = Field(default=600.0, gt=0)  # a "new" signal resolves
    error_spike_factor: float = Field(default=5.0, gt=1)
    error_spike_min_count: int = Field(default=20, ge=1)  # in 5 minutes
    # Incidents (Step 12).
    correlation_interval_s: float = Field(default=15.0, gt=0)
    correlation_window_s: float = Field(default=900.0, gt=0)  # same incident if within
    deploy_lookback_s: float = Field(default=3600.0, gt=0)  # nearest deployment before
    mitigate_after_s: float = Field(default=300.0, ge=0)  # all signals resolved this long
    # Investigations (Step 17): the job waits this long after the incident opens, so
    # related signals are grouped and the change shows in the telemetry.
    investigation_delay_s: float = Field(default=90.0, ge=0)
    collector_timeout_s: float = Field(default=60.0, gt=0, le=600)
    worker_concurrency: int = Field(default=2, ge=1, le=16)
    worker_poll_interval_s: float = Field(default=5.0, gt=0)
    worker_heartbeat_s: float = Field(default=10.0, gt=0)
    worker_stale_after_s: float = Field(default=120.0, gt=0)
    worker_job_timeout_s: float = Field(default=900.0, gt=0)
    jobs_retention_days: int = Field(default=14, ge=1)
    loki_url: str = "http://127.0.0.1:3100"
    jaeger_url: str = "http://127.0.0.1:16686"
    telemetry_timeout_s: float = Field(default=10.0, gt=0, le=60)
    telemetry_max_response_bytes: int = Field(default=5 * 1024 * 1024, ge=1024)
    # LLM gateway (Step 15). Ollama runs natively on the Mac (Metal); a container
    # reaches it at http://host.containers.internal:11434.
    ollama_url: str = Field(default="http://127.0.0.1:11434", pattern=r"^https?://")
    llm_model: str = "qwen3:8b"  # one model for every task (D2), unless overridden
    llm_embed_model: str = "nomic-embed-text:v1.5"
    # Per-task overrides, JSON: {"report": "qwen3:8b"} and {"rca": true}.
    llm_task_models: dict[str, str] = Field(default_factory=dict)
    llm_task_thinking: dict[str, bool] = Field(default_factory=dict)
    llm_num_ctx: int = Field(default=16384, ge=2048, le=131072)
    llm_max_output_tokens: int = Field(default=8192, ge=64)  # thinking included
    llm_temperature: float = Field(default=0.1, ge=0, le=2)
    llm_seed: int = 42
    llm_keep_alive: str = Field(default="30m", pattern=r"^(-1|0|[0-9]+(ms|s|m|h))$")
    llm_connect_timeout_s: float = Field(default=5.0, gt=0)
    # No token for this long = stalled (covers loading a model from disk).
    llm_stall_timeout_s: float = Field(default=180.0, gt=0)
    llm_timeout_s: float = Field(default=900.0, gt=0)  # one whole request
    llm_transport_retries: int = Field(default=1, ge=0, le=5)  # unavailable or timed out
    llm_schema_retries: int = Field(default=2, ge=0, le=5)  # reply did not match the schema
    # Off by default: prompts carry (redacted) evidence. Kept this many days.
    llm_store_payloads: bool = False
    llm_payload_retention_days: int = Field(default=30, ge=1)
    llm_payload_prune_interval_s: float = Field(default=3600.0, gt=0)

    @field_validator("github_webhook_secret", mode="before")
    @classmethod
    def _empty_is_unset(cls, value: object) -> object:
        return None if value in ("", None) else value

    @field_validator("prober_allow_hosts", mode="before")
    @classmethod
    def _comma_separated(cls, value: object) -> object:
        if isinstance(value, str):
            return [h.strip().lower() for h in value.split(",") if h.strip()]
        return value

    @model_validator(mode="after")
    def _prod_requires_real_secret(self) -> "Settings":
        if self.env is Environment.PROD:
            key = self.secret_key.get_secret_value()
            if key == _DEV_SECRET_KEY or len(key) < 32:
                raise ValueError("SENTINEL_SECRET_KEY must be set to >= 32 random chars in prod")
            internal = self.internal_auth_secret.get_secret_value()
            if internal == _DEV_INTERNAL_SECRET or len(internal) < 32:
                raise ValueError("SENTINEL_INTERNAL_AUTH_SECRET must be >= 32 random chars in prod")
            if not self.cookie_secure:
                raise ValueError("SENTINEL_COOKIE_SECURE must be true in prod")
            github = (
                self.github_webhook_secret.get_secret_value()
                if self.github_webhook_secret
                else None
            )
            if github is not None and (github == _DEV_GITHUB_SECRET or len(github) < 20):
                raise ValueError("SENTINEL_GITHUB_WEBHOOK_SECRET: >= 20 random chars in prod")
            if self.prober_allow_hosts:
                raise ValueError("SENTINEL_PROBER_ALLOW_HOSTS is for development only")
            if self.health_check_min_interval_s < 30:
                raise ValueError("SENTINEL_HEALTH_CHECK_MIN_INTERVAL_S must be >= 30 in prod")
        return self

    @property
    def effective_migration_url(self) -> SecretStr:
        return self.migration_database_url or self.database_url

    @property
    def is_prod(self) -> bool:
        return self.env is Environment.PROD


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings (cached; call ``cache_clear`` in tests)."""
    return Settings()
