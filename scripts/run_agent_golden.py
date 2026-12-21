"""Post golden questions to a running agent API (POST /runs) and print a summary of each run.

Start the MCP server and the agent API first. Usage: run_agent_golden.py outcome-01 adversarial-01
Prints tool names only for progress, never an API key or token.
"""

import json
import os
import sys
from pathlib import Path
from typing import cast

import httpx

GOLDEN = Path(__file__).resolve().parents[1] / "evals" / "golden_v1.jsonl"


def question_for(qid: str) -> str:
    for line in GOLDEN.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["id"] == qid:
            return str(row["question"])
    raise SystemExit(f"unknown golden id: {qid}")


def summarize(events: list[dict[str, object]]) -> list[str]:
    """Human-readable lines for one run's events."""
    names = [
        str(e.get("name") or e.get("event")) for e in events if e["type"] == "progress"
    ]
    retrieved = {
        pid
        for e in events
        if e["type"] == "retrieved"
        for pid in cast(list[int], e["passage_ids"])
    }  # type: ignore[attr-defined]
    lines = [f"events (tool names): {names}", f"retrieved passages: {len(retrieved)}"]
    for e in events:
        if e["type"] == "result":
            draft = e["draft"]
            status = "succeeded" if draft["citations"] else "abstained"  # type: ignore[index]
            lines.append(f"draft status: {status} (internal draft, not final)")
            for c in draft["citations"]:  # type: ignore[index]
                lines.append(f"  citation P{c['passage_id']}: {c['quote']!r}")
            lines.append(f"turns: {e['turns']}  cost: ${e['cost_usd']:.4f}")
        elif e["type"] == "error":
            lines.append(
                f"error: {e['reason']}  turns: {e['turns']}  cost: ${e['cost_usd']:.4f}"
            )
    return lines


def run(url: str, qid: str) -> list[str]:
    events: list[dict[str, object]] = []
    with httpx.stream(
        "POST", url, json={"question": question_for(qid)}, timeout=600
    ) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if line.strip():
                events.append(json.loads(line))
    return summarize(events)


def main() -> int:
    url = os.environ.get("AGENT_URL", "http://127.0.0.1:8002/runs")
    for qid in sys.argv[1:] or ["outcome-01"]:
        print(f"== {qid}")
        print("\n".join(run(url, qid)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
