"""API settings, read from the environment (and .env). Secrets are never logged."""

import os
from collections.abc import Mapping
from decimal import Decimal

from core.contracts import RunLimits
from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr, model_validator

DEFAULT_AGENT_URL = "http://127.0.0.1:8002"
DEFAULT_USER_DAILY_LIMIT = 10
DEFAULT_GLOBAL_DAILY_LIMIT = 100


def default_limits() -> RunLimits:
    return RunLimits(
        max_cost_usd=Decimal("0.50"),
        max_tokens=500_000,
        max_turns=8,
        timeout_seconds=120,
    )


class Settings(BaseModel):
    database_url: SecretStr = Field(min_length=1)
    agent_url: str = DEFAULT_AGENT_URL
    # The local test identity of ADR 0005. Never allowed on Cloud Run.
    local_identity: bool = False
    on_cloud_run: bool = False
    user_daily_limit: int = Field(default=DEFAULT_USER_DAILY_LIMIT, ge=1)
    global_daily_limit: int = Field(default=DEFAULT_GLOBAL_DAILY_LIMIT, ge=1)
    lease_seconds: int = Field(default=150, ge=1)
    max_attempts: int = Field(default=2, ge=1)
    deadline_seconds: float = Field(default=120.0, gt=0)
    tail_poll_seconds: float = Field(default=0.25, gt=0)
    tail_max_seconds: float = Field(default=180.0, gt=0)
    limits: RunLimits = Field(default_factory=default_limits)
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1, le=65535)

    @model_validator(mode="after")
    def refuse_test_identity_on_cloud_run(self) -> "Settings":
        if self.local_identity and self.on_cloud_run:
            raise ValueError("the local test identity must not be enabled on Cloud Run")
        return self

    @model_validator(mode="after")
    def lease_outlasts_deadline(self) -> "Settings":
        # Otherwise a second worker could claim a run that is still executing.
        if self.lease_seconds <= self.deadline_seconds:
            raise ValueError("lease_seconds must be longer than deadline_seconds")
        return self


def int_setting(env: Mapping[str, str], name: str, default: int) -> int:
    """An integer from the environment. A missing or blank value keeps the default."""
    value = env.get(name, "").strip()
    return int(value) if value else default


def load_settings(env: Mapping[str, str] | None = None) -> Settings:
    """Read DATABASE_URL, AGENT_URL, API_LOCAL_IDENTITY, API_HOST, API_PORT, K_SERVICE and,
    optionally, API_USER_DAILY_LIMIT and API_GLOBAL_DAILY_LIMIT (the code defaults apply if unset)."""
    if env is None:
        load_dotenv()
        env = os.environ
    if not env.get("DATABASE_URL"):
        raise RuntimeError("DATABASE_URL not set; see .env.example")
    return Settings(
        database_url=SecretStr(env["DATABASE_URL"]),
        agent_url=env.get("AGENT_URL") or DEFAULT_AGENT_URL,
        local_identity=env.get("API_LOCAL_IDENTITY") == "1",
        on_cloud_run=bool(env.get("K_SERVICE")),
        host=env.get("API_HOST", "127.0.0.1"),
        port=int(env.get("API_PORT", "8000")),
        user_daily_limit=int_setting(
            env, "API_USER_DAILY_LIMIT", DEFAULT_USER_DAILY_LIMIT
        ),
        global_daily_limit=int_setting(
            env, "API_GLOBAL_DAILY_LIMIT", DEFAULT_GLOBAL_DAILY_LIMIT
        ),
    )
