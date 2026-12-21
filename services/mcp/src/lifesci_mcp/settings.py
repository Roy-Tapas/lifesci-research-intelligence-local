"""Service settings, read from the environment (and .env). Secrets are never logged."""

import os

from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr

TOKEN_HEADER = "X-MCP-Token"


class Settings(BaseModel):
    database_url: SecretStr = Field(min_length=1)
    token: SecretStr = Field(min_length=16)
    host: str = "127.0.0.1"
    port: int = Field(default=8001, ge=1, le=65535)
    # Extra Host header values to accept, for example "mcp:8001" for the compose network.
    allowed_hosts: list[str] = Field(default_factory=list)


def parse_hosts(value: str) -> list[str]:
    """Split a comma-separated list of Host header values, dropping blanks."""
    return [part.strip() for part in value.split(",") if part.strip()]


def load_settings() -> Settings:
    """Read MCP_DATABASE_URL, MCP_TOKEN, MCP_HOST, MCP_PORT and MCP_ALLOWED_HOSTS (comma-separated).

    Fails if a secret is missing."""
    load_dotenv()
    missing = [k for k in ("MCP_DATABASE_URL", "MCP_TOKEN") if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f"{', '.join(missing)} not set; see .env.example")
    return Settings(
        database_url=SecretStr(os.environ["MCP_DATABASE_URL"]),
        token=SecretStr(os.environ["MCP_TOKEN"]),
        host=os.environ.get("MCP_HOST", "127.0.0.1"),
        port=int(os.environ.get("MCP_PORT", "8001")),
        allowed_hosts=parse_hosts(os.environ.get("MCP_ALLOWED_HOSTS", "")),
    )
