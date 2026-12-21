"""Run the baseline cited answer on 5 golden_v1 questions (PAID: Claude + Vertex embedding calls).

Usage: uv run python scripts/run_baseline_golden.py
"""

import sys
from decimal import Decimal
from pathlib import Path

import psycopg
from evals.golden import load_golden
from lifesci_agent.baseline import answer_question, make_client
from lifesci_agent.baseline_record import build_record, save_record
from retrieval.embed import Embedder
from retrieval.migrate import database_url

GOLDEN = Path(__file__).resolve().parents[1] / "evals" / "golden_v1.jsonl"
RESULTS = Path(__file__).resolve().parents[1] / "docs" / "results"
IDS = (
    "outcome-01",
    "comparison-01",
    "evidence_gap-01",
    "no_answer-01",
    "adversarial-01",
)


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    questions = {q.id: q for q in load_golden(GOLDEN)}
    client = make_client()
    embedder = Embedder()
    total = Decimal(0)
    items = []
    with psycopg.connect(database_url()) as conn:
        for qid in IDS:
            q = questions[qid]
            r = answer_question(
                conn, q.question, client=client, embed=embedder.embed_query
            )
            total += r.usage.est_cost_usd
            items.append((qid, q.question, q.should_abstain, r))
            u = r.usage
            print("=" * 78)
            print(f"{qid} (should_abstain={q.should_abstain})")
            print(f"Q: {q.question}")
            print(f"status: {r.status.value}   model: {r.model}")
            print(f"A: {r.answer}")
            for c in r.citations:
                print(f"  cite P{c.passage_id}: {c.pmcid} / {c.section}")
            for lim in r.limitations:
                print(f"  limitation: {lim}")
            print(f"flags: {[f.value for f in r.flags]}")
            print(
                f"tokens: in={u.input_tokens} out={u.output_tokens} "
                f"cache_read={u.cache_read_tokens} cache_write={u.cache_write_tokens}  "
                f"cost=${u.est_cost_usd:.5f}"
            )
    print("=" * 78)
    print(f"total estimated cost: ${total:.5f}")
    print(f"saved: {save_record(build_record(items), RESULTS)}")


if __name__ == "__main__":
    main()
