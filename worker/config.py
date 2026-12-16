from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Worker configuration. Each field is read from the env var of the same name (upper case)."""

    model_config = SettingsConfigDict(frozen=True)

    queue_db_path: str = "data/jobs.db"
    provider_url: str = "http://127.0.0.1:8099"
    provider_api_key: str = "sk_test_4f9a2c71e0b84d3a"
    provider_timeout: float = Field(2.0, gt=0, description="seconds")
    worker_poll_interval: float = Field(1.0, gt=0, description="seconds between polls when idle")

    # Chaos testing: probability that the process is killed while handling a job.
    # Used in staging to simulate OOM kills and deploys. 0 disables it.
    chaos_kill_rate: float = Field(0.0, ge=0, le=1)
    chaos_seed: str = "1"
