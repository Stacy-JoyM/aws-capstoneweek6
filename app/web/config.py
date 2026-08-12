"""Shared settings for the e-commerce web service."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "Resilient Shop"
    environment: str = "local"

    database_url: str = "postgresql+psycopg2://shop:shop@localhost:5432/shop"
    redis_url: str = "redis://localhost:6379/0"
    cache_ttl_seconds: int = 60

    aws_region: str = "us-east-1"
    aws_endpoint_url: str | None = None
    sqs_queue_url: str = ""
    # When empty, local mode skips real SQS publishes (logs only).
    use_sqs: bool = True

    seed_demo_data: bool = True


@lru_cache
def get_settings() -> Settings:
    return Settings()
