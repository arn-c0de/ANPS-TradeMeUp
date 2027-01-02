"""Application configuration using Pydantic Settings."""
from pathlib import Path
from typing import Literal, Self
from urllib.parse import quote, urlencode

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Application Version
VERSION = "1.0.6"


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=str(Path(__file__).parent.parent.parent / ".env.local"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        hide_input_in_errors=True,
        # .env.local may hold keys meant for Docker Compose, e.g. POSTGRES_PASSWORD
        extra="ignore",
    )

    # Application
    app_env: str = Field(default="local", alias="APP_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    secret_key: str = Field(default="", alias="SECRET_KEY", repr=False)

    # API
    api_v1_prefix: str = Field(default="/api/v1", alias="API_V1_PREFIX")
    api_trusted_hosts: list[str] = Field(
        default=["localhost", "127.0.0.1", "api"], alias="API_TRUSTED_HOSTS"
    )
    cors_origins: list[str] = Field(default_factory=list, alias="CORS_ORIGINS")
    api_postgres_user: str = Field(default="", alias="API_POSTGRES_USER")
    api_postgres_password: SecretStr = Field(default=SecretStr(""), alias="API_POSTGRES_PASSWORD", repr=False)
    worker_postgres_user: str = Field(default="", alias="WORKER_POSTGRES_USER")
    worker_postgres_password: SecretStr = Field(default=SecretStr(""), alias="WORKER_POSTGRES_PASSWORD", repr=False)
    dashboard_postgres_user: str = Field(default="", alias="DASHBOARD_POSTGRES_USER")
    dashboard_postgres_password: SecretStr = Field(default=SecretStr(""), alias="DASHBOARD_POSTGRES_PASSWORD", repr=False)

    # Database - PostgreSQL required
    # Use docker-compose up -d to start PostgreSQL with pgvector
    database_url: str = Field(
        default="postgresql://trademeup_user@localhost:5432/trademeup",
        alias="DATABASE_URL",
        repr=False,
    )
    postgres_host: str = Field(default="", alias="POSTGRES_HOST")
    postgres_user: str = Field(default="trademeup_user", alias="POSTGRES_USER")
    postgres_password: SecretStr = Field(default=SecretStr(""), alias="POSTGRES_PASSWORD", repr=False)
    postgres_db: str = Field(default="trademeup", alias="POSTGRES_DB")

    @model_validator(mode="after")
    def set_container_database_url(self) -> Self:
        if self.postgres_host:
            user = quote(self.postgres_user, safe="")
            password = quote(self.postgres_password.get_secret_value(), safe="")
            query = urlencode({"host": self.postgres_host, "dbname": self.postgres_db}, quote_via=quote)
            self.database_url = f"postgresql://{user}:{password}@/?{query}"
        return self

    # Redis (optional for local dev)
    redis_url: str = Field(default="redis://localhost:6379/0", alias="REDIS_URL", repr=False)
    redis_password: SecretStr = Field(default=SecretStr(""), alias="REDIS_PASSWORD", repr=False)

    # LLM Configuration
    llm_provider: Literal["ollama", "openai", "anthropic"] = Field(
        default="ollama",
        alias="LLM_PROVIDER"
    )

    # Ollama (local)
    ollama_base_url: str = Field(default="http://localhost:11434", alias="OLLAMA_BASE_URL")
    ollama_model: str = Field(default="llama2", alias="OLLAMA_MODEL")

    # OpenAI
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY", repr=False)
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")
    openai_base_url: str = Field(default="", alias="OPENAI_BASE_URL")  # Optional: for custom endpoints/proxies

    # Anthropic
    anthropic_api_key: str = Field(default="", alias="ANTHROPIC_API_KEY", repr=False)
    anthropic_model: str = Field(default="claude-haiku-5-5", alias="ANTHROPIC_MODEL")
    # How much Claude thinks before it answers. The pipeline asks for short
    # extractions, where thinking costs more time and tokens than the answer.
    anthropic_effort: Literal["low", "medium", "high"] = Field(default="low", alias="ANTHROPIC_EFFORT")

    # API Keys for data sources
    news_api_key: str = Field(default="", alias="NEWS_API_KEY", repr=False)
    alpha_vantage_key: str = Field(default="", alias="ALPHA_VANTAGE_KEY", repr=False)

    # Model Settings
    model_path: str = Field(default="./models", alias="MODEL_PATH")
    default_temperature: float = Field(default=0.1, alias="DEFAULT_TEMPERATURE")
    max_tokens: int = Field(default=4096, alias="MAX_TOKENS")
    # LLM requests in flight at once. 0 picks a default for the provider.
    llm_concurrency: int = Field(default=0, ge=0, le=32, alias="LLM_CONCURRENCY")

    # Pipeline Phase Settings (enable/disable phases to optimize token usage)
    enable_fact_checking: bool = Field(default=True, alias="ENABLE_FACT_CHECKING")
    # Nothing in the application reads the embeddings yet
    enable_embeddings: bool = Field(default=True, alias="ENABLE_EMBEDDINGS")
    enable_calibration: bool = Field(default=True, alias="ENABLE_CALIBRATION")
    enable_meta_strategy: bool = Field(default=True, alias="ENABLE_META_STRATEGY")
    enable_scenarios: bool = Field(default=True, alias="ENABLE_SCENARIOS")
    pipeline_interval_minutes: int = Field(default=5, ge=1, alias="PIPELINE_INTERVAL_MINUTES")

    # Prediction Settings
    # The score is the weight of the article (0.6 to 0.75 for nearly all)
    # times its relevance to the entity, see ImpactScoringAgent.EXPOSURE_WEIGHTS
    min_prediction_impact_threshold: float = Field(default=0.4, alias="MIN_PREDICTION_IMPACT_THRESHOLD")
    # Predictions start at the time of the analysis, when older news is priced in
    max_news_age_days: int = Field(default=7, ge=1, alias="MAX_NEWS_AGE_DAYS")
    # News moves a price for one or two sessions. An article older than this
    # still gets its analysis, but no new prediction.
    max_prediction_news_age_hours: int = Field(
        default=48, ge=1, alias="MAX_PREDICTION_NEWS_AGE_HOURS"
    )


# Global settings instance
settings = Settings()
