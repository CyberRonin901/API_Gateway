from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables"""

    model_config = SettingsConfigDict(extra="ignore")

    app_name: str = "CopilotService"
    app_port: int = 8090

    database_url: str = "postgresql://copilot:copilot@copilot-postgres:5432/copilot"
    embedding_dim: int = 1536
    schema_path: str = "app/db/schema.sql"

    prometheus_url: str = "http://prometheus:9091"
    loki_url: str = "http://loki:3100"

    llm_api_key: str = ""
    llm_model: str = ""


settings = Settings()
