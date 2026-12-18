from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEFAULT_LLM_MODEL = "gemini-2.5-flash"


class Settings(BaseSettings):
    """Application settings loaded from environment variables"""

    model_config = SettingsConfigDict(extra="ignore")

    app_name: str = "CopilotService"
    app_port: int = 8090

    database_url: str = "postgresql://copilot:copilot@copilot-postgres:5432/copilot"
    embedding_dim: int = 1536
    schema_path: str = "app/db/schema.sql"

    prometheus_url: str = "http://prometheus:9090"
    loki_url: str = "http://loki:3100"

    llm_api_key: str = ""
    llm_model: str = _DEFAULT_LLM_MODEL
    embedding_model: str = "gemini-embedding-2"
    embedding_api_key: str = ""
    runbooks_dir: str = "docs/rag"
    rag_default_top_k: int = 3
    app_timezone: str = ""

    # --- Chat orchestrator settings ---
    chat_max_tool_calls: int = Field(default=10, ge=0)
    chat_history_limit: int = Field(default=20, ge=0)
    chat_timeout_seconds: float = Field(default=90.0, gt=0)

    # --- Incident RCA background task settings ---
    rca_attach_delay_seconds: float = Field(default=18.0, ge=0)
    rca_max_tool_calls: int = Field(default=6, ge=0)
    rca_timeout_seconds: float = Field(default=90.0, gt=0)
    rca_prefetch_log_limit: int = Field(default=20, ge=1, le=100)

    @property
    def resolved_llm_api_key(self) -> str:
        """Return the configured LLM API key."""
        return self.llm_api_key.strip()

    @property
    def resolved_llm_model(self) -> str:
        """Return the configured LLM model, defaulting to gemini-2.5-flash."""
        return self.llm_model.strip() or _DEFAULT_LLM_MODEL

    @property
    def resolved_embedding_api_key(self) -> str:
        """Return the configured embedding API key, falling back to LLM_API_KEY."""
        return (self.embedding_api_key or self.llm_api_key).strip()

    # --- PromQL metric names (Spring Cloud Gateway + Resilience4j defaults) ---
    metric_http_requests_total: str = "spring_cloud_gateway_requests_seconds_count"
    metric_http_requests_seconds_bucket: str = "spring_cloud_gateway_requests_seconds_bucket"
    metric_circuit_breaker_state: str = "resilience4j_circuitbreaker_state"
    metric_rate_limit_rejected_total: str = "gateway_ratelimit_rejected_total"

    # --- Route -> circuit breaker name map ---
    # Maps gateway route IDs to Resilience4j circuit breaker names.
    # Your FilterChainConfig uses route "SERVICE-A" with breaker name "CIRCUIT-BREAKER".
    # Override via env var: CIRCUIT_BREAKER_ROUTE_MAP='{"SERVICE-A":"CIRCUIT-BREAKER"}'
    circuit_breaker_route_map: dict[str, str] = {
        "SERVICE-A": "CIRCUIT-BREAKER",
    }

    # --- Loki log query settings ---
    loki_gateway_container: str = "api-gateway"
    loki_level_field: str = "level"
    loki_route_field: str = "route"
    loki_status_field: str = "status"
    loki_error_level: str = "ERROR"

    # --- Live logs API & SSE stream settings ---
    logs_default_window: str = "15m"
    logs_default_limit: int = 100
    logs_max_limit: int = 500
    logs_stream_poll_interval_seconds: float = 2.0
    logs_stream_initial_lookback_seconds: int = 30
    logs_stream_batch_limit: int = 100
    logs_stream_keepalive_seconds: float = 15.0

    # --- Detector loop & rule thresholds ---
    detector_enabled: bool = True
    detector_interval_seconds: float = 15.0
    detector_window: str = "1m"
    detector_min_requests: int = 20
    detector_error_rate_threshold: float = 0.05
    detector_p99_latency_ms_threshold: float = 1000.0
    detector_error_log_threshold: int = 10
    detector_breach_consecutive: int = 3
    detector_resolve_consecutive: int = 4
    detector_stale_seconds: float = 60.0
    detector_gateway_job: str = "api-gateway"


settings = Settings()
