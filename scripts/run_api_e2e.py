"""Run one golden question through a running API (agentic or baseline) and print what came back.

Start MCP, the agent service and the API (API_LOCAL_IDENTITY=1) first. Makes paid model calls.
Usage: run_api_e2e.py outcome-01 [agentic|baseline]
Prints SSE event types, the final status and citations. No token or key is read or printed.
"""

import json
import os
import sys
import uuid
from pathlib import Path

import httpx

GOLDEN = Path(__file__).resolve().parents[1] / "evals" / "golden_v1.jsonl"


def question_for(qid: str) -> str:
    for line in GOLDEN.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if row["id"] == qid:
            return str(row["question"])
    raise SystemExit(f"unknown golden id: {qid}")


def parse_sse(text: str) -> list[tuple[str, dict[str, object]]]:
    out: list[tuple[str, dict[str, object]]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            key, _, value = line.partition(":")
            if value and not line.startswith(":"):
                fields[key] = value.strip()
        if "data" in fields:
            out.append((fields.get("event", "message"), json.loads(fields["data"])))
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined,union-attr]  # Unicode answers
    qid = sys.argv[1] if len(sys.argv) > 1 else "outcome-01"
    mode = sys.argv[2] if len(sys.argv) > 2 else "agentic"
    base = os.environ.get("API_URL", "http://127.0.0.1:8000")
    headers = {
        "X-Local-User-Sub": "e2e-user",
        "X-Local-User-Email": "e2e@local.invalid",
    }
    with httpx.Client(
        base_url=base, headers=headers, timeout=httpx.Timeout(120, connect=5)
    ) as c:
        replay = os.environ.get(
            "REPLAY_RUN_ID"
        )  # stream a stored run: no new agent call
        session = (
            ""
            if replay
            else c.post("/v1/sessions").raise_for_status().json()["session_id"]
        )
        accepted = (
            None
            if replay
            else c.post(
                f"/v1/sessions/{session}/messages",
                json={
                    "content": question_for(qid),
                    "mode": mode,
                    "idempotency_key": f"e2e-{uuid.uuid4().hex[:16]}",
                },
            )
        )
        if replay:
            run_id = replay
        else:
            assert accepted is not None
            print(f"POST messages -> {accepted.status_code} {accepted.json()}")
            accepted.raise_for_status()
            run_id = accepted.json()["run_id"]
        response = c.get(f"/v1/runs/{run_id}/events")
        print(f"GET events -> {response.status_code}")
        events = parse_sse(response.text)
    print("event types:", [name for name, _ in events])
    name, data = events[-1]
    result = data.get("result") or {}
    assert isinstance(result, dict)
    print(f"final event: {name}  status: {result.get('status')}")
    print(f"answer: {result.get('answer')}")
    for cite in result.get("citations") or []:
        print(
            f"  citation P{cite['passage_id']} {cite['document_id']} [{cite['section']}] {cite['source_url']}"
        )
        print(f"    quote: {cite['quote']!r}")
    for limitation in result.get("limitations") or []:
        print(f"  limitation: {limitation}")
    return 0 if result.get("status") == "succeeded" else 1


if __name__ == "__main__":
    sys.exit(main())
