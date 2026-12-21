"""Tests for lifesci_agent.agent_settings."""

import pytest
from lifesci_agent import agent_settings as s


@pytest.fixture(autouse=True)
def no_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s, "load_dotenv", lambda: None)


def test_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("MCP_TOKEN", "t")
    for var in ("AGENT_MAX_TURNS", "AGENT_MAX_BUDGET_USD", "MCP_URL", "CLAUDE_MODEL"):
        monkeypatch.delenv(var, raising=False)
    cfg = s.load_agent_settings()
    assert (cfg.max_turns, cfg.max_budget_usd, cfg.mcp_url) == (
        8,
        0.5,
        s.DEFAULT_MCP_URL,
    )
    assert cfg.model == "claude-sonnet-5-5"


def test_env_overrides_and_secrets_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-k")
    monkeypatch.setenv("MCP_TOKEN", "t")
    monkeypatch.setenv("AGENT_MAX_TURNS", "3")
    monkeypatch.setenv("AGENT_MAX_BUDGET_USD", "0.1")
    cfg = s.load_agent_settings()
    assert (cfg.max_turns, cfg.max_budget_usd) == (3, 0.1)
    assert "secret-k" not in repr(cfg)


def test_missing_secret_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("MCP_TOKEN", "t")
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        s.load_agent_settings()
