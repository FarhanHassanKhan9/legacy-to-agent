from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. Every value can be set by an environment variable of the same name."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    legacy_base_url: str = "http://legacy-dispatch:8080"
    legacy_api_key: str = "NV-DSP-7731"
    legacy_timeout_s: float = 4.0
    legacy_max_attempts: int = 3
    legacy_backoff_base_s: float = 0.2

    breaker_failure_threshold: int = 5
    breaker_reset_after_s: float = 20.0

    pricebook_path: str = "/data/pricebook/pricebook.csv"
    database_url: str = "sqlite+aiosqlite:///./gateway.db"

    # Shared secret the voice agent presents. Rotate per environment.
    api_token: str = "change-me"
    # Signs slot tokens so the agent can only book slots the gateway actually offered.
    slot_signing_key: str = "change-me-too"
    availability_max_days: int = 7

    # Read-only token for the ops dashboard, so dispatch staff never hold the agent's write token.
    ops_token: str = "ops-dev-token"
    # Used only for the dashboard's "estimated revenue booked" figure. Set from the client's real data.
    avg_ticket_usd: float = 350.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
