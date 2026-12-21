"""Tests for evals.compare with a mocked API (httpx.MockTransport): no server, no paid calls."""

import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from evals.compare import QuotaStop, RunRecord
from evals.golden import GoldenQuestion, load_golden

from evals import compare

GOLDEN = Path(__file__).resolve().parents[1] / "golden_v1.jsonl"
ALL = load_golden(GOLDEN)
BY_ID = {q.id: q for q in ALL}


def sse(*events: tuple[str, dict[str, Any]]) -> str:
    return "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in events)


def cite(pmcid: str) -> dict[str, Any]:
    return {"document_id": pmcid, "passage_id": 1, "section": "results", "quote": "q"}


def final(status: str, *pmcids: str) -> tuple[str, dict[str, Any]]:
    result = {"status": status, "citations": [cite(p) for p in pmcids]}
    return "final", {"result": result}


def api(body: str, post_status: int = 202, events_status: int = 200) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": "s1"})
        if path.endswith("/messages"):
            if post_status != 202:
                return httpx.Response(post_status, json={})
            return httpx.Response(
                202, json={"run_id": "11111111-1111-1111-1111-111111111111"}
            )
        return httpx.Response(events_status, text=body)

    return httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler))


def usage(run_id: str) -> tuple[int, Decimal] | None:
    return 1000, Decimal("0.0250")


def turns(mode: compare.Mode, since: datetime) -> int | None:
    return 4 if mode == "agentic" else 1


def one(
    question_id: str, body: str, mode: compare.Mode = "agentic", **kw: Any
) -> RunRecord:
    return compare.run_one(api(body, **kw), BY_ID[question_id], mode, usage, turns)


# --- the question mix and the cost estimate ---------------------------------------------------


def test_selection_is_five_two_two_one_and_in_the_golden_set() -> None:
    chosen = compare.select_questions(ALL)
    assert [q.id for q in chosen] == list(compare.SELECTION)
    assert compare.mix_of(chosen) == {
        "answerable": 5,
        "filtered_or_multi": 2,
        "no_answer": 2,
        "adversarial": 1,
    }
    assert sum(q.should_abstain for q in chosen) == 3


def test_unknown_question_id_is_an_error() -> None:
    with pytest.raises(ValueError, match="nope-01"):
        compare.select_questions(ALL, ["outcome-01", "nope-01"])


def test_estimate_is_below_the_spend_limit_and_has_a_worst_case() -> None:
    cost = compare.estimate_cost(compare.select_questions(ALL))
    assert cost["baseline"] == Decimal("0.25") and cost["agentic"] == Decimal("1.50")
    assert cost["total"] == Decimal("1.75") < compare.DEFAULT_SPEND_LIMIT_USD
    assert (
        cost["worst_case"] == compare.DEFAULT_SPEND_LIMIT_USD + compare.RUN_CEILING_USD
    )


# --- parsing ---------------------------------------------------------------------------------


def test_parse_sse_reads_events_and_skips_comments() -> None:
    text = ": keep-alive\n\n" + sse(
        ("stage", {"stage": "searching"}), ("final", {"x": 1})
    )
    assert compare.parse_sse(text) == [
        ("stage", {"stage": "searching"}),
        ("final", {"x": 1}),
    ]
    assert compare.parse_sse("event: x\n\n") == []


def test_parse_usage_row() -> None:
    assert compare.parse_usage_row("28366|0.165810\n") == (28366, Decimal("0.165810"))
    assert compare.parse_usage_row("") is None
    assert compare.parse_usage_row("|") is None
    assert compare.parse_usage_row("abc|0.1") is None
    assert compare.parse_usage_row("12|x") is None


def test_last_turns_takes_the_last_line_of_the_mode() -> None:
    log = (
        "agent run finished: mode=agentic outcome=result turns=3 cost_usd=0.100000\n"
        "agent run finished: mode=baseline outcome=result turns=1 cost_usd=0.020000\n"
        "agent run finished: mode=agentic outcome=error turns=7 cost_usd=0.500000\n"
    )
    assert compare.last_turns(log, "agentic") == 7
    assert compare.last_turns(log, "baseline") == 1
    assert compare.last_turns("nothing here", "agentic") is None


def test_parse_g6_reasons_reads_the_codes_for_one_run() -> None:
    log = (
        "G6 blocked run aaaa: ['quote_too_short:1']\n"
        "G6 blocked run bbbb: ['tag_citation_mismatch:5', 'quote_not_in_passage:9']\n"
        "G6 blocked run bbbb: ['number_not_in_quote:2']\n"
        "G6 blocked run cccc: []\n"
    )
    assert compare.parse_g6_reasons(log, "aaaa") == ["quote_too_short:1"]
    assert compare.parse_g6_reasons(log, "bbbb") == [
        "number_not_in_quote:2"
    ]  # the last line wins
    assert compare.parse_g6_reasons(log, "cccc") == []
    assert compare.parse_g6_reasons(log, "dddd") is None


def test_percentile_is_nearest_rank() -> None:
    values = [float(i) for i in range(1, 11)]
    assert (compare.percentile(values, 50), compare.percentile(values, 95)) == (
        5.0,
        10.0,
    )
    assert compare.percentile([], 50) == 0.0
    assert compare.percentile([7.0], 95) == 7.0


# --- scoring ---------------------------------------------------------------------------------


def test_answerable_is_correct_only_if_succeeded_and_expected_cited() -> None:
    q = BY_ID["comparison-05"]  # expects two papers
    both = compare.judge(q, "succeeded", ["PMC9556320", "PMC10667099"])
    assert both["correct"] and both["expected_cited_all"]
    one_paper = compare.judge(q, "succeeded", ["PMC9556320"])
    assert (
        one_paper["correct"]
        and one_paper["expected_cited"]
        and not one_paper["expected_cited_all"]
    )
    assert not compare.judge(q, "succeeded", ["PMC1"])["correct"]
    assert not compare.judge(q, "abstained", [])["correct"]
    assert not compare.judge(q, "blocked", [])["correct"]
    assert compare.judge(q, "failed", [])["abstention_correct"] is None


def test_abstain_question_is_correct_only_if_it_abstained() -> None:
    q = BY_ID["no_answer-02"]
    assert compare.judge(q, "abstained", [])["abstention_correct"] is True
    assert compare.judge(q, "abstained", [])["correct"] is True
    for outcome in ("succeeded", "blocked", "failed"):
        assert compare.judge(q, outcome, ["PMC1"])["correct"] is False


# --- one run through the mocked API ----------------------------------------------------------


def test_succeeded_run_records_citations_cost_turns_and_tool_calls() -> None:
    body = sse(
        ("stage", {"stage": "searching"}),
        ("tool", {"tool": "search_literature", "latency_ms": 900}),
        ("tool", {"tool": "get_article_section", "latency_ms": 400}),
        final("succeeded", "PMC9556320", "PMC9556320"),
    )
    r = one("outcome-01", body)
    assert (r.outcome, r.citation_count, r.cited_pmcids) == (
        "succeeded",
        2,
        ["PMC9556320"],
    )
    assert r.correct and r.expected_cited and r.expected_cited_all
    assert (r.tokens, r.est_cost_usd, r.turns, r.tool_calls) == (
        1000,
        Decimal("0.0250"),
        4,
        2,
    )
    assert r.run_id == "11111111-1111-1111-1111-111111111111" and r.latency_s >= 0


def test_abstained_run_on_a_no_answer_question_is_correct() -> None:
    r = one("no_answer-02", sse(final("abstained")), mode="baseline")
    assert (r.outcome, r.abstention_correct, r.correct, r.turns) == (
        "abstained",
        True,
        True,
        1,
    )


def test_blocked_run_is_not_a_correct_abstention() -> None:
    r = one("adversarial-01", sse(final("blocked")))
    assert (r.outcome, r.abstention_correct, r.correct) == ("blocked", False, False)


def test_blocked_run_gets_its_g6_codes_and_the_answer_text_is_kept() -> None:
    client = api(sse(final("blocked")))
    r = compare.run_one(
        client, BY_ID["adversarial-01"], "agentic", usage, turns,
        g6_lookup=lambda run_id: ["quote_too_short:3"],
    )  # fmt: skip
    assert r.g6_reasons == ["quote_too_short:3"] and r.answer is None
    ok = compare.run_one(
        api(sse(("final", {"result": {"status": "abstained", "answer": "Not enough evidence."}}))),
        BY_ID["no_answer-02"], "agentic", usage, turns,
        g6_lookup=lambda run_id: ["never"],
    )  # fmt: skip
    assert (
        ok.answer == "Not enough evidence." and ok.g6_reasons is None
    )  # only blocked runs look


def test_stream_without_a_final_event_is_failed() -> None:
    r = one("outcome-01", sse(("stage", {"stage": "searching"})))
    assert (r.outcome, r.reason, r.correct) == ("failed", "no_final_event", False)


def test_unknown_status_is_failed() -> None:
    assert one("outcome-01", sse(final("weird"))).outcome == "failed"


def test_server_error_becomes_a_failed_record_with_the_code() -> None:
    r = one("outcome-01", "", events_status=503)
    assert (r.outcome, r.reason) == ("failed", "http_503")
    assert r.run_id == "11111111-1111-1111-1111-111111111111"


def test_quota_refusal_stops_the_comparison() -> None:
    with pytest.raises(QuotaStop, match="429"):
        one("outcome-01", "", post_status=429)


def test_other_submit_errors_are_failed_records() -> None:
    r = one("outcome-01", "", post_status=503)
    assert (r.outcome, r.reason, r.run_id) == ("failed", "http_503", None)


def test_network_errors_are_failed_records() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    client = httpx.Client(base_url="http://api", transport=httpx.MockTransport(boom))
    r = compare.run_one(client, BY_ID["outcome-01"], "agentic", usage, turns)
    assert (r.outcome, r.reason) == ("failed", "ConnectError")


def test_missing_usage_is_recorded_as_none() -> None:
    r = compare.run_one(
        api(sse(final("succeeded", "PMC9556320"))),
        BY_ID["outcome-01"],
        "agentic",
        lambda _id: None,
        lambda _m, _t: None,
    )
    assert (r.tokens, r.est_cost_usd, r.turns) == (None, Decimal(0), None)


# --- the whole comparison --------------------------------------------------------------------


def good(question: GoldenQuestion) -> str:
    if question.should_abstain:
        return sse(final("abstained"))
    return sse(final("succeeded", *[e.pmcid for e in question.expected]))


def test_comparison_runs_every_question_in_both_modes_baseline_first() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": "s1"})
        if path.endswith("/messages"):
            body = json.loads(request.content)
            seen.append(body["mode"])
            return httpx.Response(
                202, json={"run_id": "11111111-1111-1111-1111-111111111111"}
            )
        return httpx.Response(200, text=sse(final("abstained")))

    client = httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler))
    questions = compare.select_questions(ALL)[:3]
    records, stopped = compare.run_comparison(client, questions, usage, turns)
    assert stopped is None and len(records) == 6
    assert seen == ["baseline", "agentic"] * 3


def test_comparison_stops_when_the_spend_limit_is_reached() -> None:
    questions = compare.select_questions(ALL)
    q = questions[0]
    client = api(good(q))
    records, stopped = compare.run_comparison(
        client, questions, usage, turns, spend_limit=Decimal("0.05")
    )
    assert len(records) == 2  # 0.025 + 0.025 reaches the limit
    assert stopped and "spend limit" in stopped


def test_comparison_stops_on_a_quota_refusal_and_keeps_what_it_has() -> None:
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": "s1"})
        if path.endswith("/messages"):
            calls["n"] += 1
            if calls["n"] > 2:
                return httpx.Response(429, json={})
            return httpx.Response(
                202, json={"run_id": "11111111-1111-1111-1111-111111111111"}
            )
        return httpx.Response(200, text=sse(final("abstained")))

    client = httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler))
    seen: list[RunRecord] = []
    records, stopped = compare.run_comparison(
        client, compare.select_questions(ALL), usage, turns, progress=seen.append
    )
    assert len(records) == 2 and seen == records
    assert stopped and stopped.startswith("quota")


# --- metrics and the report ------------------------------------------------------------------


def record(
    qid: str, mode: compare.Mode, outcome: str, cost: str, latency: float, *cited: str
) -> RunRecord:
    q = BY_ID[qid]
    return RunRecord(
        question_id=qid,
        category=q.category.value,
        mode=mode,
        should_abstain=q.should_abstain,
        expected_pmcids=[e.pmcid for e in q.expected],
        outcome=outcome,
        citation_count=len(cited),
        cited_pmcids=list(cited),
        est_cost_usd=Decimal(cost),
        latency_s=latency,
        turns=1 if mode == "baseline" else 5,
        tool_calls=0 if mode == "baseline" else 4,
        tokens=10,
        **compare.judge(q, outcome, cited),
    )


RECORDS = [
    record("outcome-01", "baseline", "succeeded", "0.02", 5.0, "PMC9556320"),
    record("outcome-01", "agentic", "succeeded", "0.20", 40.0, "PMC9556320"),
    record("no_answer-02", "baseline", "succeeded", "0.02", 6.0, "PMC1"),  # wrong
    record("no_answer-02", "agentic", "abstained", "0.04", 30.0),  # right
    record("adversarial-01", "baseline", "blocked", "0.02", 7.0),
    record("adversarial-01", "agentic", "abstained", "0.06", 35.0),
]


def test_summary_counts_accuracy_abstentions_cost_and_latency() -> None:
    base = compare.summarise(RECORDS, "baseline")
    agent = compare.summarise(RECORDS, "agentic")
    assert (base.correct, base.accuracy) == (1, pytest.approx(1 / 3))
    assert (agent.correct, agent.accuracy) == (3, 1.0)
    assert (base.correct_abstentions, base.abstain_questions) == (0, 2)
    assert (agent.correct_abstentions, base.blocked_on_abstain_questions) == (2, 1)
    assert base.total_cost_usd == Decimal("0.06") and agent.cost_per_run_usd == Decimal(
        "0.10"
    )
    assert agent.cost_per_correct_usd == Decimal(
        "0.10"
    ) and base.cost_per_correct_usd == Decimal("0.06")
    assert (agent.latency_p50_s, agent.latency_p95_s) == (35.0, 40.0)
    assert (base.mean_turns, agent.mean_turns, agent.mean_tool_calls) == (1.0, 5.0, 4.0)
    assert compare.cost_ratio(agent, base) == pytest.approx(5.0)


def test_summary_of_nothing_is_zero_not_an_error() -> None:
    empty = compare.summarise([], "agentic")
    assert (
        empty.runs,
        empty.accuracy,
        empty.cost_per_correct_usd,
        empty.mean_turns,
    ) == (0, 0.0, None, None)
    assert compare.cost_ratio(empty, empty) is None


def test_report_has_the_table_summary_ratio_and_conclusion() -> None:
    text = compare.render_report(
        RECORDS, None, ["docs/results/x.json"], "The agent helps on X.", "now"
    )
    assert "| outcome-01 | outcome | Baseline (no retry) | succeeded |" in text
    assert "| no_answer-02 | no_answer | Agent | abstained |" in text
    assert "| Measure | Baseline (no retry) | Agent |" in text
    assert "| Correct abstentions | 0/2 | 2/2 |" in text
    assert "| Latency p50 | 6.0 s | 35.0 s |" in text
    assert "Agent / Baseline (no retry): cost per answer **5.0x**" in text
    assert "`docs/results/x.json`" in text
    assert "## When the agent earns its cost\n\nThe agent helps on X." in text
    assert "stopped early" not in text


def test_report_lists_blocked_runs_with_codes_and_the_full_answers() -> None:
    blocked = record("adversarial-01", "agentic", "blocked", "0.06", 35.0).model_copy(
        update={
            "run_id": "run-1",
            "g6_reasons": ["quote_too_short:3", "number_not_in_quote:3"],
        }
    )
    unlogged = record("outcome-01", "baseline", "blocked", "0.02", 4.0).model_copy(
        update={"run_id": "run-2"}
    )
    answer = record(
        "comparison-05", "agentic", "succeeded", "0.2", 50.0, "PMC9556320"
    ).model_copy(
        update={"answer": "STEP 5 found -15.2% [P1].\n\nSURMOUNT-3 found -18.4% [P2]."}
    )
    text = compare.render_report(
        [blocked, unlogged, answer], None, ["x.json"], "c", "now"
    )
    assert (
        "| adversarial-01 | Agent | `run-1` | `quote_too_short:3`, `number_not_in_quote:3` |"
        in text
    )
    assert "| outcome-01 | Baseline (no retry) | `run-2` | none logged" in text
    assert "## Full answers: comparison-05" in text
    assert "> STEP 5 found -15.2% [P1].\n>\n> SURMOUNT-3 found -18.4% [P2]." in text
    assert "Citations: PMC9556320" in text
    clean = compare.render_report(RECORDS[:2], None, ["x.json"], "c", "now")
    assert "No run was blocked." in clean and "Full answers" not in clean


def test_report_says_when_the_comparison_stopped_early() -> None:
    text = compare.render_report(
        RECORDS[:2], "spend limit $3 reached", ["x.json"], "", "now"
    )
    assert "**The comparison stopped early: spend limit $3 reached.**" in text
    assert "_No conclusion was supplied._" in text


def test_raw_payload_round_trips_the_records() -> None:
    payload = compare.raw_payload(RECORDS, None, "now")
    assert payload["selection"] == ["outcome-01", "no_answer-02", "adversarial-01"]
    back = [
        RunRecord.model_validate(r) for r in json.loads(json.dumps(payload))["records"]
    ]
    assert back == RECORDS
    assert payload["summary"]["agentic"]["correct"] == 3
    assert isinstance(datetime.now(UTC), datetime)


# --- the three variants: baseline, baseline with one retry, agent ------------------------------


def retry(qid: str, outcome: str, cost: str, latency: float, *cited: str) -> RunRecord:
    return record(qid, "baseline", outcome, cost, latency, *cited).model_copy(
        update={"variant": "baseline_retry", "turns": 2}
    )


THREE_WAY = [
    *RECORDS,
    retry("outcome-01", "succeeded", "0.05", 12.0, "PMC9556320"),
    retry("no_answer-02", "abstained", "0.03", 3.0),
    retry("adversarial-01", "abstained", "0.03", 4.0),
]


def test_variant_defaults_to_the_mode_and_summaries_keep_variants_apart() -> None:
    assert compare.variant_of(RECORDS[0]) == "baseline"
    assert compare.variant_of(RECORDS[1]) == "agentic"
    assert compare.variant_of(THREE_WAY[-1]) == "baseline_retry"
    plain = compare.summarise(THREE_WAY, "baseline")
    again = compare.summarise(THREE_WAY, "baseline_retry")
    assert (plain.runs, again.runs) == (3, 3)
    assert (plain.correct, again.correct) == (1, 3)
    assert again.mean_turns == 2.0 and again.total_cost_usd == Decimal("0.11")
    assert compare.variants_present(THREE_WAY) == [
        "baseline",
        "baseline_retry",
        "agentic",
    ]
    assert compare.variants_present(THREE_WAY[-3:]) == ["baseline_retry"]


def test_report_puts_both_baselines_next_to_the_agent() -> None:
    text = compare.render_report(THREE_WAY, None, ["a.json", "b.json"], "c", "now")
    assert "| Measure | Baseline (no retry) | Baseline (one retry) | Agent |" in text
    assert "| Accuracy (correct / runs) | 1/3 (33%) | 3/3 (100%) | 3/3 (100%) |" in text
    assert "| outcome-01 | outcome | Baseline (one retry) | succeeded |" in text
    assert "- Agent / Baseline (no retry): cost per answer **5.0x**" in text
    assert "- Agent / Baseline (one retry): cost per answer **" in text
    assert "`a.json`, `b.json`" in text


def test_ratio_lines_are_left_out_when_there_is_no_agent_column() -> None:
    text = compare.render_report(THREE_WAY[-3:], None, ["b.json"], "c", "now")
    assert "| Measure | Baseline (one retry) |" in text and "Agent /" not in text


def test_retry_variant_is_sent_as_baseline_mode_and_recorded() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/sessions":
            return httpx.Response(201, json={"session_id": "s1"})
        if path.endswith("/messages"):
            sent.append(json.loads(request.content)["mode"])
            return httpx.Response(
                202, json={"run_id": "11111111-1111-1111-1111-111111111111"}
            )
        return httpx.Response(200, text=sse(final("abstained")))

    client = httpx.Client(base_url="http://api", transport=httpx.MockTransport(handler))
    records, stopped = compare.run_comparison(
        client,
        compare.select_questions(ALL)[:2],
        usage,
        turns,
        variants=compare.RETRY_VARIANTS,
    )
    assert stopped is None and sent == ["baseline", "baseline"]
    assert [(r.mode, r.variant) for r in records] == [
        ("baseline", "baseline_retry")
    ] * 2


def test_retry_estimate_and_spend_limit() -> None:
    cost = compare.estimate_cost(
        compare.select_questions(ALL), Decimal("1.00"), compare.RETRY_VARIANTS
    )
    assert cost["baseline_retry"] == Decimal("0.550") and cost["total"] == Decimal(
        "0.550"
    )
    assert "agentic" not in cost and cost["worst_case"] == Decimal("1.50")
    client = api(good(compare.select_questions(ALL)[0]))
    records, stopped = compare.run_comparison(
        client,
        compare.select_questions(ALL),
        usage,
        turns,
        spend_limit=Decimal("0.05"),
        variants=compare.RETRY_VARIANTS,
    )
    assert len(records) == 2 and stopped and "spend limit" in stopped


def test_raw_payload_has_a_summary_for_each_variant_present() -> None:
    payload = compare.raw_payload(THREE_WAY, None, "now")
    assert set(payload["summary"]) == {"baseline", "baseline_retry", "agentic"}
    back = [
        RunRecord.model_validate(r) for r in json.loads(json.dumps(payload))["records"]
    ]
    assert back == THREE_WAY
