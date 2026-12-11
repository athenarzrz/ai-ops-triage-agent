from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment or .env file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    openai_api_key: str | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"

    ops_db_path: Path = Path("data/ai_ops.db")
    outbound_webhook_url: str | None = None

    auto_approve_confidence: float = 0.80
    high_value_review_threshold: float = 5000.0


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
