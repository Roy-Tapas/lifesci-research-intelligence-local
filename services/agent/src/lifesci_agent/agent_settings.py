"""Agent runtime settings, read from the environment (and .env). Secrets are never logged."""

import os

from dotenv import load_dotenv
from pydantic import BaseModel, Field, SecretStr

from lifesci_agent.baseline import model_name

DEFAULT_MCP_URL = "http://127.0.0.1:8001/mcp"


class AgentSettings(BaseModel):
    anthropic_api_key: SecretStr = Field(min_length=1)
    model: str = Field(min_length=1)
    mcp_url: str = DEFAULT_MCP_URL
    mcp_token: SecretStr = Field(min_length=1)
    max_turns: int = Field(default=8, ge=1)
    max_budget_usd: float = Field(default=0.50, gt=0)


def load_agent_settings() -> AgentSettings:
    """Read ANTHROPIC_API_KEY, MCP_TOKEN, CLAUDE_MODEL, MCP_URL, AGENT_MAX_TURNS, AGENT_MAX_BUDGET_USD."""
    load_dotenv()
    missing = [k for k in ("ANTHROPIC_API_KEY", "MCP_TOKEN") if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f"{', '.join(missing)} not set; see .env.example")
    return AgentSettings(
        anthropic_api_key=SecretStr(os.environ["ANTHROPIC_API_KEY"]),
        model=model_name(),
        mcp_url=os.environ.get("MCP_URL") or DEFAULT_MCP_URL,
        mcp_token=SecretStr(os.environ["MCP_TOKEN"]),
        max_turns=int(os.environ.get("AGENT_MAX_TURNS") or 8),
        max_budget_usd=float(os.environ.get("AGENT_MAX_BUDGET_USD") or 0.50),
    )
