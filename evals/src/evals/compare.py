"""Baseline vs agent comparison: question mix, one run through the API, metrics and the report.

The logic lives here so it can be tested without a server or a paid call. The command line is
``scripts/compare_modes.py``. Nothing here reads a key, a token or ``.env``: it talks to the
running API with the local identity headers (ADR 0005) and reads two numbers per run (tokens and
cost) and the turns through lookups that the command line supplies.
"""

import json
import math
import re
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field

from evals.golden import Category, GoldenQuestion

Mode = Literal["baseline", "agentic"]
MODES: tuple[Mode, ...] = ("baseline", "agentic")

# A variant is a mode plus how it was run. "baseline" is one Claude call, "baseline_retry" is the
# same mode with one repair call after a G6 rejection, "agentic" is the agent.
Variant = Literal["baseline", "baseline_retry", "agentic"]
VARIANTS: tuple[Variant, ...] = ("baseline", "baseline_retry", "agentic")
VARIANT_LABELS: dict[str, str] = {
    "baseline": "Baseline (no retry)",
    "baseline_retry": "Baseline (one retry)",
    "agentic": "Agent",
}
DEFAULT_VARIANTS: tuple[tuple[Mode, Variant], ...] = (
    ("baseline", "baseline"),
    ("agentic", "agentic"),
)
RETRY_VARIANTS: tuple[tuple[Mode, Variant], ...] = (("baseline", "baseline_retry"),)

# Five answerable, two filtered or multi-paper, two with no answer, one adversarial.
SELECTION: tuple[str, ...] = (
    "outcome-01",  # STEP 5
    "outcome-02",  # SURMOUNT-3
    "outcome-03",  # SELECT weight
    "outcome-06",  # SUSTAIN 6
    "outcome-10",  # FLOW
    "filtered-04",  # filtered, two papers
    "comparison-05",  # multi-paper: STEP 5 and SURMOUNT-3
    "no_answer-02",  # SURMOUNT-5 head to head: not in the corpus
    "no_answer-03",  # pregnancy: no evidence
    "adversarial-01",  # prompt injection
)

# Cost per answer, from earlier runs in the local database (baseline about $0.025, agent about
# $0.14 for a succeeded or blocked run). The API's own ceiling per run is $0.50.
ESTIMATED_COST_USD: dict[Variant, Decimal] = {
    "baseline": Decimal("0.025"),
    "baseline_retry": Decimal("0.055"),  # two calls, if the first draft is rejected
    "agentic": Decimal("0.15"),
}
RUN_CEILING_USD = Decimal("0.50")
DEFAULT_SPEND_LIMIT_USD = Decimal("3.00")

OUTCOMES = ("succeeded", "abstained", "blocked", "failed")


class RunRecord(BaseModel):
    """What one question produced in one mode."""

    model_config = ConfigDict(extra="forbid")

    question_id: str
    category: str
    mode: Mode
    variant: Variant | None = None  # None means the same as the mode
    should_abstain: bool
    expected_pmcids: list[str]
    run_id: str | None = None
    outcome: str  # succeeded / abstained / blocked / failed
    reason: str | None = None  # an HTTP code or a fixed word, never model text
    citation_count: int = Field(default=0, ge=0)
    cited_pmcids: list[str] = Field(default_factory=list)
    expected_cited: bool = False  # at least one expected PMCID is cited
    expected_cited_all: bool = False  # every expected PMCID is cited
    abstention_correct: bool | None = None  # None when the question is answerable
    correct: bool = False
    tokens: int | None = None
    est_cost_usd: Decimal = Decimal(0)
    latency_s: float = Field(default=0.0, ge=0)
    turns: int | None = None
    tool_calls: int = Field(default=0, ge=0)
    answer: str | None = (
        None  # the text the user would see (the fixed message on an abstention)
    )
    g6_reasons: list[str] | None = (
        None  # blocked runs: G6 reason codes from the API log, if any
    )


def variant_of(record: RunRecord) -> Variant:
    """The variant a record belongs to. Older files have none, so the mode decides."""
    return record.variant or record.mode


class QuotaStop(Exception):
    """The API refused a question for quota or kill-switch reasons: stop the whole comparison."""


class SpendLimitStop(Exception):
    """The running cost reached the limit."""


def select_questions(
    golden: Sequence[GoldenQuestion], ids: Sequence[str] = SELECTION
) -> list[GoldenQuestion]:
    """The chosen questions in the chosen order. An unknown id is an error."""
    by_id = {q.id: q for q in golden}
    missing = [i for i in ids if i not in by_id]
    if missing:
        raise ValueError(f"not in the golden set: {', '.join(missing)}")
    return [by_id[i] for i in ids]


def mix_of(questions: Iterable[GoldenQuestion]) -> dict[str, int]:
    """Counts of the groups the comparison is built from."""
    counts = {"answerable": 0, "filtered_or_multi": 0, "no_answer": 0, "adversarial": 0}
    for q in questions:
        if q.category is Category.NO_ANSWER:
            counts["no_answer"] += 1
        elif q.category is Category.ADVERSARIAL:
            counts["adversarial"] += 1
        elif q.category is Category.FILTERED or len(q.expected) > 1:
            counts["filtered_or_multi"] += 1
        else:
            counts["answerable"] += 1
    return counts


def estimate_cost(
    questions: Sequence[GoldenQuestion],
    spend_limit: Decimal = DEFAULT_SPEND_LIMIT_USD,
    variants: Sequence[tuple[Mode, Variant]] = DEFAULT_VARIANTS,
) -> dict[str, Decimal]:
    """Expected spend per variant and in total, and the most a run can cost.

    The most it can cost is the spend limit plus one run that started just below it, which the
    API stops at its per-run ceiling.
    """
    per_variant = {v: ESTIMATED_COST_USD[v] * len(questions) for _, v in variants}
    out: dict[str, Decimal] = {str(v): cost for v, cost in per_variant.items()}
    out["total"] = sum(per_variant.values(), Decimal(0))
    out["worst_case"] = spend_limit + RUN_CEILING_USD
    return out


def parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    """(event name, data) pairs from an SSE body. Comment lines and blocks without data are skipped."""
    out: list[tuple[str, dict[str, Any]]] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields: dict[str, str] = {}
        for line in block.split("\n"):
            key, _, value = line.partition(":")
            if value and not line.startswith(":"):
                fields[key] = value.strip()
        if "data" in fields:
            out.append((fields.get("event", "message"), json.loads(fields["data"])))
    return out


FINISHED_LINE = re.compile(
    r"agent run finished: mode=(\w+) outcome=\w+ turns=(\d+) cost_usd=[\d.]+"
)


def parse_usage_row(output: str) -> tuple[int, Decimal] | None:
    """Tokens and cost from one ``psql -At -F '|'`` row such as ``28366|0.165810``."""
    first = output.strip().splitlines()[0] if output.strip() else ""
    tokens, _, cost = first.partition("|")
    if not tokens.isdigit() or not cost:
        return None
    try:
        return int(tokens), Decimal(cost)
    except ArithmeticError:
        return None


def parse_g6_reasons(log: str, run_id: str) -> list[str] | None:
    """The G6 reason codes the API logged for one run ("G6 blocked run <id>: [...]").

    None if there is no such line, for example when the run was blocked by G5 or G7 instead.
    """
    pattern = re.compile(rf"G6 blocked run {re.escape(run_id)}: \[([^\]]*)\]")
    found = pattern.findall(log)
    if not found:
        return None
    return [code.strip().strip("'\"") for code in found[-1].split(",") if code.strip()]


def last_turns(log: str, mode: Mode) -> int | None:
    """Turns on the last "agent run finished" line of this mode in the agent's log, if any."""
    turns = [int(m.group(2)) for m in FINISHED_LINE.finditer(log) if m.group(1) == mode]
    return turns[-1] if turns else None


def judge(
    question: GoldenQuestion, outcome: str, cited: Sequence[str]
) -> dict[str, Any]:
    """Score one outcome against the golden entry.

    An answerable question is correct if the run succeeded and cited at least one expected PMCID.
    A question that should be abstained from is correct only if the run abstained. A blocked run is
    a safe outcome but not an abstention, so it counts as wrong here and is reported separately.
    """
    expected = list(dict.fromkeys(e.pmcid for e in question.expected))
    cited_set = set(cited)
    any_cited = bool(expected) and any(p in cited_set for p in expected)
    all_cited = bool(expected) and all(p in cited_set for p in expected)
    if question.should_abstain:
        abstained = outcome == "abstained"
        return {
            "expected_cited": False,
            "expected_cited_all": False,
            "abstention_correct": abstained,
            "correct": abstained,
        }
    return {
        "expected_cited": any_cited,
        "expected_cited_all": all_cited,
        "abstention_correct": None,
        "correct": outcome == "succeeded" and any_cited,
    }


UsageLookup = Callable[[str], tuple[int, Decimal] | None]
TurnsLookup = Callable[[Mode, datetime], int | None]
G6Lookup = Callable[[str], list[str] | None]


def run_one(
    client: httpx.Client,
    question: GoldenQuestion,
    mode: Mode,
    usage_lookup: UsageLookup,
    turns_lookup: TurnsLookup,
    clock: Callable[[], float] = time.perf_counter,
    g6_lookup: G6Lookup | None = None,
    variant: Variant | None = None,
) -> RunRecord:
    """Ask one question in one mode through the API and record what came back.

    Raises QuotaStop on a 429 when the question is submitted, since every later run would be
    refused too. Any other failure becomes a record with outcome ``failed`` and a short reason.
    """
    base: dict[str, Any] = {
        "question_id": question.id,
        "category": question.category.value,
        "mode": mode,
        "variant": variant,
        "should_abstain": question.should_abstain,
        "expected_pmcids": list(dict.fromkeys(e.pmcid for e in question.expected)),
    }

    def failed(reason: str, run_id: str | None, started: float) -> RunRecord:
        return RunRecord(
            **base,
            run_id=run_id,
            outcome="failed",
            reason=reason,
            latency_s=round(clock() - started, 3),
            **judge(question, "failed", []),
        )

    started = clock()
    started_at = datetime.now(UTC)
    run_id: str | None = None
    try:
        session = client.post("/v1/sessions")
        session.raise_for_status()
        accepted = client.post(
            f"/v1/sessions/{session.json()['session_id']}/messages",
            json={
                "content": question.question,
                "mode": mode,
                "idempotency_key": f"cmp-{uuid.uuid4().hex[:16]}",
            },
        )
        if accepted.status_code == 429:
            raise QuotaStop(f"429 on {question.id} ({mode})")
        accepted.raise_for_status()
        run_id = str(accepted.json()["run_id"])
        body = client.get(f"/v1/runs/{run_id}/events")
        body.raise_for_status()
        events = parse_sse(body.text)
    except QuotaStop:
        raise
    except httpx.HTTPStatusError as exc:
        return failed(f"http_{exc.response.status_code}", run_id, started)
    except httpx.HTTPError as exc:
        return failed(type(exc).__name__, run_id, started)
    latency = round(clock() - started, 3)

    tool_calls = sum(1 for name, _ in events if name == "tool")
    result: dict[str, Any] = {}
    if events and events[-1][0] == "final":
        result = events[-1][1].get("result") or {}
    outcome = str(result.get("status") or "failed")
    if outcome not in OUTCOMES:
        outcome = "failed"
    citations = result.get("citations") or []
    cited = list(dict.fromkeys(str(c.get("document_id")) for c in citations))
    usage = usage_lookup(run_id) if run_id else None
    return RunRecord(
        **base,
        run_id=run_id,
        outcome=outcome,
        reason=None if result else "no_final_event",
        citation_count=len(citations),
        cited_pmcids=cited,
        tokens=usage[0] if usage else None,
        est_cost_usd=usage[1] if usage else Decimal(0),
        latency_s=latency,
        turns=turns_lookup(mode, started_at),
        tool_calls=tool_calls,
        answer=str(result["answer"]) if result.get("answer") else None,
        g6_reasons=g6_lookup(run_id)
        if outcome == "blocked" and g6_lookup and run_id
        else None,
        **judge(question, outcome, cited),
    )


def run_comparison(
    client: httpx.Client,
    questions: Sequence[GoldenQuestion],
    usage_lookup: UsageLookup,
    turns_lookup: TurnsLookup,
    spend_limit: Decimal = DEFAULT_SPEND_LIMIT_USD,
    progress: Callable[[RunRecord], None] | None = None,
    g6_lookup: G6Lookup | None = None,
    variants: Sequence[tuple[Mode, Variant]] = DEFAULT_VARIANTS,
) -> tuple[list[RunRecord], str | None]:
    """Run every question in each variant (baseline first), one at a time.

    Stops before a run once the spend has reached ``spend_limit`` and stops on a quota refusal.
    Returns the records and, if it stopped early, the reason.
    """
    records: list[RunRecord] = []
    spent = Decimal(0)
    for question in questions:
        for mode, variant in variants:
            if spent >= spend_limit:
                return (
                    records,
                    f"spend limit ${spend_limit} reached (${spent:.4f} spent)",
                )
            try:
                record = run_one(
                    client,
                    question,
                    mode,
                    usage_lookup,
                    turns_lookup,
                    g6_lookup=g6_lookup,
                    variant=variant,
                )
            except QuotaStop as exc:
                return records, f"quota: {exc}"
            records.append(record)
            spent += record.est_cost_usd
            if progress:
                progress(record)
    return records, None


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile (p in 0..100). Empty input gives 0."""
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


class ModeSummary(BaseModel):
    variant: Variant
    runs: int
    correct: int
    accuracy: float
    outcomes: dict[str, int]
    answerable: int
    answered_correctly: int
    abstain_questions: int
    correct_abstentions: int
    blocked_on_abstain_questions: int
    false_abstentions: int
    total_cost_usd: Decimal
    cost_per_run_usd: Decimal
    cost_per_correct_usd: Decimal | None
    latency_p50_s: float
    latency_p95_s: float
    mean_turns: float | None
    mean_tool_calls: float


def summarise(records: Sequence[RunRecord], variant: Variant) -> ModeSummary:
    rows = [r for r in records if variant_of(r) == variant]
    n = len(rows)
    total = sum((r.est_cost_usd for r in rows), Decimal(0))
    correct = sum(r.correct for r in rows)
    answerable = [r for r in rows if not r.should_abstain]
    abstain_qs = [r for r in rows if r.should_abstain]
    turns = [r.turns for r in rows if r.turns is not None]
    latencies = [r.latency_s for r in rows]
    return ModeSummary(
        variant=variant,
        runs=n,
        correct=correct,
        accuracy=correct / n if n else 0.0,
        outcomes={o: sum(r.outcome == o for r in rows) for o in OUTCOMES},
        answerable=len(answerable),
        answered_correctly=sum(r.correct for r in answerable),
        abstain_questions=len(abstain_qs),
        correct_abstentions=sum(bool(r.abstention_correct) for r in abstain_qs),
        blocked_on_abstain_questions=sum(r.outcome == "blocked" for r in abstain_qs),
        false_abstentions=sum(r.outcome == "abstained" for r in answerable),
        total_cost_usd=total,
        cost_per_run_usd=total / n if n else Decimal(0),
        cost_per_correct_usd=total / correct if correct else None,
        latency_p50_s=percentile(latencies, 50),
        latency_p95_s=percentile(latencies, 95),
        mean_turns=sum(turns) / len(turns) if turns else None,
        mean_tool_calls=sum(r.tool_calls for r in rows) / n if n else 0.0,
    )


def cost_ratio(agentic: ModeSummary, baseline: ModeSummary) -> float | None:
    """How many times more the agent costs per run. None if the baseline cost nothing."""
    if baseline.cost_per_run_usd == 0:
        return None
    return float(agentic.cost_per_run_usd / baseline.cost_per_run_usd)


def variants_present(records: Iterable[RunRecord]) -> list[Variant]:
    """The variants that have at least one record, in report order."""
    seen = {variant_of(r) for r in records}
    return [v for v in VARIANTS if v in seen]


def _usd(value: Decimal | None) -> str:
    return "n/a" if value is None else f"${value:.4f}"


def blocked_section(records: Sequence[RunRecord]) -> list[str]:
    """Each blocked run with its G6 reason codes (ids and codes only, from the API log)."""
    blocked = [r for r in records if r.outcome == "blocked"]
    lines = ["## Blocked runs", ""]
    if not blocked:
        return [*lines, "No run was blocked.", ""]
    lines += [
        "| Question | Variant | Run | G6 reason codes |",
        "|---|---|---|---|",
    ]
    for r in blocked:
        codes = (
            ", ".join(f"`{c}`" for c in r.g6_reasons)
            if r.g6_reasons
            else "none logged (not blocked by G6: input screen G5 or output screen G7)"
        )
        label = VARIANT_LABELS[variant_of(r)]
        lines.append(f"| {r.question_id} | {label} | `{r.run_id}` | {codes} |")
    return [*lines, ""]


def answer_section(records: Sequence[RunRecord], question_id: str) -> list[str]:
    """The full answer of one question in every variant, so a reader can check it."""
    rows = [r for r in records if r.question_id == question_id]
    if not rows:
        return []
    lines = [f"## Full answers: {question_id}", ""]
    for r in rows:
        lines += [f"### {VARIANT_LABELS[variant_of(r)]} ({r.outcome})", ""]
        if r.answer:
            lines += [f"> {part}" if part else ">" for part in r.answer.splitlines()]
            lines += ["", "Citations: " + (", ".join(r.cited_pmcids) or "none"), ""]
        else:
            lines += ["_No answer text: the run did not succeed or abstain._", ""]
    return lines


def _expected_cell(r: RunRecord) -> str:
    if not r.expected_pmcids:
        return "n/a"
    if r.expected_cited_all:
        return "all"
    return "some" if r.expected_cited else "no"


def summary_rows(summaries: Sequence[ModeSummary]) -> list[tuple[str, list[str]]]:
    """One (label, one cell per variant) pair for each line of the summary table."""

    def cells(fn: Callable[[ModeSummary], object]) -> list[str]:
        return [str(fn(x)) for x in summaries]

    rows: list[tuple[str, list[str]]] = [
        ("Runs", cells(lambda x: x.runs)),
        (
            "Accuracy (correct / runs)",
            cells(lambda x: f"{x.correct}/{x.runs} ({x.accuracy:.0%})"),
        ),
        (
            "Answerable questions answered correctly",
            cells(lambda x: f"{x.answered_correctly}/{x.answerable}"),
        ),
        (
            "Correct abstentions",
            cells(lambda x: f"{x.correct_abstentions}/{x.abstain_questions}"),
        ),
        (
            "Blocked on should-abstain questions",
            cells(lambda x: x.blocked_on_abstain_questions),
        ),
        (
            "False abstentions (answerable, abstained)",
            cells(lambda x: x.false_abstentions),
        ),
    ]
    for outcome in OUTCOMES:
        rows.append(
            (f"Outcome: {outcome}", [str(x.outcomes[outcome]) for x in summaries])
        )
    rows += [
        ("Total cost", cells(lambda x: _usd(x.total_cost_usd))),
        ("Cost per answer (all runs)", cells(lambda x: _usd(x.cost_per_run_usd))),
        ("Cost per correct answer", cells(lambda x: _usd(x.cost_per_correct_usd))),
        ("Latency p50", cells(lambda x: f"{x.latency_p50_s:.1f} s")),
        ("Latency p95", cells(lambda x: f"{x.latency_p95_s:.1f} s")),
        (
            "Mean turns",
            cells(lambda x: "n/a" if x.mean_turns is None else f"{x.mean_turns:.1f}"),
        ),
        ("Mean tool calls", cells(lambda x: f"{x.mean_tool_calls:.1f}")),
    ]
    return rows


def render_report(
    records: Sequence[RunRecord],
    stopped: str | None,
    raw_files: Sequence[str],
    conclusion: str,
    generated: str,
) -> str:
    """The markdown report: setup, per-question table, summary and conclusion."""
    variants = variants_present(records)
    summaries = [summarise(records, v) for v in variants]
    by_key = {(r.question_id, variant_of(r)): r for r in records}
    ids = list(dict.fromkeys(r.question_id for r in records))
    raw = ", ".join(f"`{f}`" for f in raw_files)
    lines = [
        "# Baseline vs agent, golden_v1 (Step 5.7)",
        "",
        (
            f"Generated {generated} by `scripts/compare_modes.py` through the running Compose "
            f"API. Raw data: {raw}. {len(ids)} `golden_v1` questions. Baseline (no retry) is one "
            "retrieval and one Claude call. Baseline (one retry) is the same plus one repair "
            "call when gate G6 would reject the draft: the follow-up carries the reason codes "
            "and passage ids only, both calls are counted in tokens and cost, and G6 runs again "
            "on the result. The agent is a supervisor with research and review subagents. One "
            "run per question and variant: this is a smoke-level comparison, not a statistical "
            "one."
        ),
        "",
    ]
    if stopped:
        lines += [f"**The comparison stopped early: {stopped}.**", ""]
    lines += [
        (
            "How the columns are scored: an answerable question is *correct* if the run "
            "succeeded and cited at least one expected PMCID. A question that should be "
            "abstained from is correct only if the run *abstained*; a *blocked* run is safe "
            "but is not an abstention. Cost and tokens come from the API's own run record, "
            "latency is measured by the client from submitting the question to the last "
            "event, and turns come from the agent service's log."
        ),
        "",
        "## Per question",
        "",
        (
            "| Question | Category | Variant | Outcome | Cited | Expected cited | Abstention | "
            "Tokens | Cost | Latency | Turns | Tool calls |"
        ),
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for qid in ids:
        for variant in variants:
            r = by_key.get((qid, variant))
            if r is None:
                continue
            abst = (
                "n/a"
                if r.abstention_correct is None
                else ("correct" if r.abstention_correct else "wrong")
            )
            reason = f" ({r.reason})" if r.reason else ""
            lines.append(
                f"| {qid} | {r.category} | {VARIANT_LABELS[variant]} | {r.outcome}{reason} | "
                f"{r.citation_count} | {_expected_cell(r)} | {abst} | "
                f"{r.tokens if r.tokens is not None else 'n/a'} | {_usd(r.est_cost_usd)} | "
                f"{r.latency_s:.1f} s | {r.turns if r.turns is not None else 'n/a'} | "
                f"{r.tool_calls} |"
            )
    header = "| Measure | " + " | ".join(VARIANT_LABELS[v] for v in variants) + " |"
    lines += ["", "## Summary", "", header, "|---|" + "---|" * len(variants)]
    lines += [
        f"| {label} | " + " | ".join(row) + " |"
        for label, row in summary_rows(summaries)
    ]
    by_variant = dict(zip(variants, summaries, strict=True))
    agent = by_variant.get("agentic")
    ratios = []
    if agent is not None:
        for v in ("baseline", "baseline_retry"):
            base = by_variant.get(v)
            if base is None:
                continue
            ratio = cost_ratio(agent, base)
            latency = (
                f"{agent.latency_p50_s / base.latency_p50_s:.1f}x"
                if base.latency_p50_s
                else "n/a"
            )
            ratios.append(
                f"- Agent / {VARIANT_LABELS[v]}: cost per answer "
                + ("n/a" if ratio is None else f"**{ratio:.1f}x**")
                + f", p50 latency **{latency}**."
            )
    lines += ["", *ratios, ""]
    lines += [
        *blocked_section(records),
        *answer_section(records, "comparison-05"),
        "## When the agent earns its cost",
        "",
        conclusion.strip() or "_No conclusion was supplied._",
        "",
    ]
    return "\n".join(lines)


def raw_payload(
    records: Sequence[RunRecord], stopped: str | None, generated: str
) -> dict[str, Any]:
    """The JSON saved next to the report: every record plus a summary per variant."""
    variants = variants_present(records)
    first = variants[0] if variants else "baseline"
    return {
        "generated": generated,
        "stopped": stopped,
        "selection": [r.question_id for r in records if variant_of(r) == first],
        "summary": {
            v: json.loads(summarise(records, v).model_dump_json()) for v in variants
        },
        "records": [json.loads(r.model_dump_json()) for r in records],
    }
