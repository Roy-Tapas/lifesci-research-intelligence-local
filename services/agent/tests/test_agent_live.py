"""Live test: spends real money and needs the MCP server. Runs only with LIVE_TESTS=1."""

import os

import pytest
from lifesci_agent.agent_settings import load_agent_settings
from lifesci_agent.runner import run_agent

pytestmark = [
    pytest.mark.skipif(os.environ.get("LIVE_TESTS") != "1", reason="set LIVE_TESTS=1"),
    pytest.mark.asyncio,
]


async def test_live_run_ends_with_result_or_error() -> None:
    events = [
        e
        async for e in run_agent(
            "What did STEP 5 report at week 104?", load_agent_settings()
        )
    ]
    assert events[-1].type in {"result", "error"}
