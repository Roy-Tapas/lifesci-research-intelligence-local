"""Run 10 golden_v1 questions through the running Compose API in baseline and agentic mode.

    uv run python scripts/compare_modes.py                  # dry run: question list and estimated cost, no calls
    uv run python scripts/compare_modes.py --run            # paid: 20 runs, stops at the spend limit
    uv run python scripts/compare_modes.py --render docs/results/compare-<time>.json --conclusion-file c.md

The paid run makes real model calls through the API (about $1.75 expected, hard stop at $3.00).
It needs the Compose stack up with API_LOCAL_IDENTITY=1. It sends the local identity headers of
ADR 0005, reads two numbers per run (tokens, cost) from the database container and the turns from
the agent container's log. It never reads .env, a key or a token.
"""

import argparse
import json
import subprocess
import sys
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
from evals.compare import (
    DEFAULT_SPEND_LIMIT_USD,
    DEFAULT_VARIANTS,
    RETRY_VARIANTS,
    SELECTION,
    Mode,
    RunRecord,
    Variant,
    estimate_cost,
    last_turns,
    mix_of,
    parse_g6_reasons,
    parse_usage_row,
    raw_payload,
    render_report,
    run_comparison,
    select_questions,
    variant_of,
)
from evals.golden import load_golden

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "evals" / "golden_v1.jsonl"
RESULTS = ROOT / "docs" / "results"
REPORT = RESULTS / "baseline-vs-agent-v1.md"
HEADERS = {
    "X-Local-User-Sub": "compare-modes",
    "X-Local-User-Email": "compare@local.invalid",
}


def compose(*args: str, timeout: int = 30) -> str:
    done = subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
        check=True,
    )
    return done.stdout + done.stderr


def usage_lookup(run_id: str) -> tuple[int, Decimal] | None:
    """Tokens and estimated cost the API recorded for one run (read-only query)."""
    uuid.UUID(run_id)  # only a real UUID goes into the query
    out = compose(
        "exec", "-T", "db", "psql", "-U", "lifesci", "-d", "lifesci", "-At", "-F", "|",
        "-c", f"SELECT tokens, est_cost_usd FROM app.runs WHERE run_id = '{run_id}'",
    )  # fmt: skip
    return parse_usage_row(out)


def turns_lookup(mode: Mode, since: datetime) -> int | None:
    """Turns from the last 'agent run finished' line of this mode in the agent log since a time."""
    stamp = since.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = compose("logs", "--no-log-prefix", "--since", stamp, "agent")
    return last_turns(out, mode)


def g6_lookup(run_id: str) -> list[str] | None:
    """G6 reason codes the API logged for a blocked run."""
    uuid.UUID(run_id)
    return parse_g6_reasons(compose("logs", "--no-log-prefix", "api"), run_id)


def show_plan(limit: Decimal, variants: tuple[tuple[Mode, Variant], ...]) -> None:
    questions = select_questions(load_golden(GOLDEN))
    cost = estimate_cost(questions, limit, variants)
    names = ", ".join(v for _, v in variants)
    print(
        f"{len(questions)} questions x {len(variants)} variants ({names}) = "
        f"{len(questions) * len(variants)} runs\n"
    )
    for i, q in enumerate(questions, start=1):
        kind = (
            "abstain"
            if q.should_abstain
            else "answer: " + ", ".join(dict.fromkeys(e.pmcid for e in q.expected))
        )
        print(f"{i:>2}. {q.id:<15} [{q.category.value}] ({kind})\n    {q.question}")
    print(f"\nMix: {mix_of(questions)}")
    parts = ", ".join(f"{v} ${cost[v]:.2f}" for _, v in variants)
    print(f"Estimated cost: {parts}, total ${cost['total']:.2f}")
    print(
        f"The script starts no new run once ${limit} is spent. Worst case ${cost['worst_case']:.2f}: "
        "one more run in flight at the $0.50 per-run ceiling."
    )
    print("No call was made. Add --run to run the comparison (paid).")


def load_records(paths: list[Path]) -> tuple[list[RunRecord], list[str]]:
    """Records from saved raw files, in the order given, and the file names for the report."""
    records: list[RunRecord] = []
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        records += [RunRecord.model_validate(r) for r in data["records"]]
    return records, [f"docs/results/{p.name}" for p in paths]


def write_report(
    records: list[RunRecord],
    stopped: str | None,
    raw_names: list[str],
    conclusion: str,
    generated: str,
) -> None:
    REPORT.write_text(
        render_report(records, stopped, raw_names, conclusion, generated),
        encoding="utf-8",
    )


def save_raw(records: list[RunRecord], stopped: str | None, generated: str) -> Path:
    raw = RESULTS / f"compare-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    raw.write_text(
        json.dumps(raw_payload(records, stopped, generated), indent=2), encoding="utf-8"
    )
    return raw


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined,union-attr]
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--run", action="store_true", help="make the paid calls")
    parser.add_argument(
        "--limit",
        type=Decimal,
        default=DEFAULT_SPEND_LIMIT_USD,
        help="stop at this spend (USD)",
    )
    parser.add_argument("--api-url", default="http://127.0.0.1:8000")
    parser.add_argument(
        "--baseline-retry",
        action="store_true",
        help="run only baseline mode with the repair retry (variant baseline_retry)",
    )
    parser.add_argument(
        "--with",
        dest="earlier",
        type=Path,
        nargs="+",
        default=[],
        help="saved raw JSON files to put in the report next to this run",
    )
    parser.add_argument(
        "--render",
        type=Path,
        nargs="+",
        help="re-render the report from saved raw JSON files",
    )
    parser.add_argument(
        "--conclusion-file", type=Path, help="markdown for the conclusion section"
    )
    args = parser.parse_args()
    conclusion = (
        args.conclusion_file.read_text(encoding="utf-8") if args.conclusion_file else ""
    )

    if args.render:
        records, names = load_records(args.render)
        generated = json.loads(args.render[-1].read_text(encoding="utf-8"))["generated"]
        write_report(records, None, names, conclusion, generated)
        print(f"wrote {REPORT}")
        return 0
    variants = RETRY_VARIANTS if args.baseline_retry else DEFAULT_VARIANTS
    if not args.run:
        show_plan(args.limit, variants)
        return 0

    questions = select_questions(load_golden(GOLDEN), SELECTION)
    with httpx.Client(
        base_url=args.api_url, headers=HEADERS, timeout=httpx.Timeout(180, connect=5)
    ) as client:
        ready = client.get("/readyz")
        if ready.status_code != 200:
            print(f"API not ready ({ready.status_code}); start the Compose stack first")
            return 1

        def progress(r: RunRecord) -> None:
            print(
                f"{r.question_id:<15} {variant_of(r):<14} {r.outcome:<10} cites={r.citation_count} "
                f"correct={r.correct} cost=${r.est_cost_usd:.4f} {r.latency_s:.1f}s turns={r.turns}",
                flush=True,
            )

        records, stopped = run_comparison(
            client,
            questions,
            usage_lookup,
            turns_lookup,
            args.limit,
            progress,
            g6_lookup,
            variants,
        )
    generated = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    raw = save_raw(records, stopped, generated)
    earlier, names = load_records(args.earlier)
    write_report(
        [*earlier, *records],
        stopped,
        [*names, f"docs/results/{raw.name}"],
        conclusion,
        generated,
    )
    spent = sum((r.est_cost_usd for r in records), Decimal(0))
    print(
        f"\n{len(records)} runs, ${spent:.4f} spent. stopped: {stopped}\nraw: {raw}\nreport: {REPORT}"
    )
    return 0 if stopped is None else 2


if __name__ == "__main__":
    sys.exit(main())
