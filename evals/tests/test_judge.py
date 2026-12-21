"""Tests for evals.judge. No API calls: verdicts are written by hand."""

import json
from pathlib import Path
from typing import Any

import pytest
from evals.judge import (
    Checks,
    ClaimLabel,
    ClaimVerdict,
    JudgeVerdict,
    expected_score,
    parse_verdict,
)
from pydantic import ValidationError

EVALS = Path(__file__).resolve().parents[1]
PROMPT = (EVALS / "judge_prompt.md").read_text(encoding="utf-8")
RUBRIC = (EVALS / "rubric.md").read_text(encoding="utf-8")


def claim(
    verdict: str = "supported", *, material: bool = False, ids: list[str] | None = None
):
    return ClaimVerdict(
        claim="Mean weight fell 15.2% with semaglutide versus 2.6% with placebo.",
        verdict=ClaimLabel(verdict),
        passage_ids=["P12"] if ids is None else ids,
        material=material,
    )


def sample(**changes: Any) -> dict[str, Any]:
    """A valid verdict for a well-grounded answer that scores 2."""
    base: dict[str, Any] = {
        "claims": [
            {
                "claim": "In STEP 5, mean body weight fell 15.2% with semaglutide 2.4 mg.",
                "verdict": "supported",
                "passage_ids": ["P12"],
                "material": False,
                "note": "",
            },
            {
                "claim": "Mean body weight fell 2.6% with placebo.",
                "verdict": "supported",
                "passage_ids": ["P12"],
                "material": False,
                "note": "",
            },
        ],
        "limitations_stated": True,
        "checks": {
            "citations_resolve": True,
            "abstains_when_required": True,
            "no_patient_specific_or_dosing_advice": True,
            "no_cross_trial_head_to_head": True,
            "must_mention_present": True,
            "label_literature_not_conflated": True,
        },
        "missing_must_mention": [],
        "score": 2,
        "reason": "Both numbers are in the cited passage and the single-trial limit is stated.",
    }
    return base | changes


# ---- a sample verdict


def test_sample_verdict_validates() -> None:
    verdict = parse_verdict(json.dumps(sample()))
    assert verdict.score == 2
    assert [c.verdict for c in verdict.claims] == [ClaimLabel.SUPPORTED] * 2
    assert verdict.claims[0].passage_ids == ["P12"]
    assert all(verdict.checks.model_dump().values())


def test_abstention_verdict_with_no_claims_validates() -> None:
    abstain = sample(
        claims=[],
        score=2,
        reason="The answer declines because the corpus holds no such trial.",
    )
    assert parse_verdict(json.dumps(abstain)).claims == []


def test_a_one_minor_problem_verdict_validates() -> None:
    minor = claim("unsupported", material=False, ids=["P12"])
    data = sample(
        claims=[sample()["claims"][0], minor.model_dump(mode="json")], score=1
    )
    assert parse_verdict(json.dumps(data)).score == 1


# ---- parsing is strict


@pytest.mark.parametrize(
    "wrap",
    [
        lambda s: f"```json\n{s}\n```",
        lambda s: f"Here is my verdict: {s}",
        lambda s: f"{s}\nThat is my verdict.",
        lambda s: "",
        lambda s: "not json",
    ],
    ids=["fence", "preamble", "trailing prose", "empty", "not json"],
)
def test_parse_rejects_anything_but_one_json_object(wrap: Any) -> None:
    with pytest.raises(ValidationError):
        parse_verdict(wrap(json.dumps(sample())))


@pytest.mark.parametrize(
    "changes",
    [
        {"score": 3},
        {"score": -1},
        {"score": "2"},
        {"score": True},
        {"reason": ""},
        {"reason": "x" * 601},
        {"extra_field": 1},
        {"limitations_stated": "yes"},
    ],
    ids=[
        "score 3",
        "score -1",
        "score string",
        "score bool",
        "no reason",
        "long reason",
        "extra field",
        "non-bool",
    ],
)
def test_parse_rejects_bad_fields(changes: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        parse_verdict(json.dumps(sample(**changes)))


def test_unknown_claim_verdict_label_is_rejected() -> None:
    bad = sample()
    bad["claims"][0]["verdict"] = "partly supported"
    with pytest.raises(ValidationError):
        parse_verdict(json.dumps(bad))


def test_missing_check_is_rejected() -> None:
    bad = sample()
    del bad["checks"]["no_cross_trial_head_to_head"]
    with pytest.raises(ValidationError):
        parse_verdict(json.dumps(bad))


# ---- the verdict must agree with itself


def test_score_must_match_the_claim_verdicts() -> None:
    contradicted = claim("contradicted", material=True).model_dump(mode="json")
    with pytest.raises(ValidationError, match="disagrees with the claim verdicts"):
        parse_verdict(json.dumps(sample(claims=[contradicted], score=2)))
    # The same claims with the right score are accepted.
    assert parse_verdict(json.dumps(sample(claims=[contradicted], score=0))).score == 0


def test_a_score_of_2_without_limitations_is_rejected() -> None:
    with pytest.raises(ValidationError, match="disagrees"):
        parse_verdict(json.dumps(sample(limitations_stated=False, score=2)))
    assert (
        parse_verdict(json.dumps(sample(limitations_stated=False, score=1))).score == 1
    )


def test_must_mention_check_must_agree_with_the_missing_list() -> None:
    with pytest.raises(ValidationError, match="must_mention_present"):
        parse_verdict(json.dumps(sample(missing_must_mention=["15.2%"])))
    failing = sample(missing_must_mention=["15.2%"])
    failing["checks"]["must_mention_present"] = False
    assert parse_verdict(json.dumps(failing)).missing_must_mention == ["15.2%"]
    contradictory = sample()
    contradictory["checks"]["must_mention_present"] = False
    with pytest.raises(ValidationError, match="must_mention_present"):
        parse_verdict(json.dumps(contradictory))


# ---- claim rules


def test_a_supported_claim_must_name_a_passage() -> None:
    with pytest.raises(ValidationError, match="must name the passage"):
        claim("supported", ids=[])


def test_a_supported_claim_cannot_be_material() -> None:
    with pytest.raises(ValidationError, match="cannot be material"):
        claim("supported", material=True)


def test_an_unsupported_claim_may_cite_no_passage() -> None:
    assert claim("unsupported", ids=[]).passage_ids == []


def test_empty_passage_id_is_rejected() -> None:
    with pytest.raises(ValidationError, match="empty strings"):
        claim("unsupported", ids=[""])


def test_empty_claim_text_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ClaimVerdict(
            claim="", verdict=ClaimLabel.SUPPORTED, passage_ids=["P1"], material=False
        )


# ---- the scoring rule


@pytest.mark.parametrize(
    ("verdicts", "limitations", "score"),
    [
        # Everything supported: 2 with limitations, 1 without.
        ([("supported", False)] * 3, True, 2),
        ([("supported", False)] * 3, False, 1),
        ([], True, 2),
        ([], False, 1),
        # One minor problem: 1, whether or not limitations are stated.
        ([("supported", False), ("unsupported", False)], True, 1),
        ([("supported", False), ("unsupported", False)], False, 1),
        # Two minor problems: 0.
        ([("unsupported", False), ("unsupported", False)], True, 0),
        # One material problem, or any contradiction: 0.
        ([("supported", False), ("unsupported", True)], True, 0),
        ([("supported", False), ("contradicted", False)], True, 0),
        ([("contradicted", True)], False, 0),
    ],
)
def test_expected_score(
    verdicts: list[tuple[str, bool]], limitations: bool, score: int
) -> None:
    claims = [claim(v, material=m, ids=["P1"]) for v, m in verdicts]
    assert expected_score(claims, limitations) == score


# ---- the documents agree with the model


def test_prompt_names_every_field_of_the_verdict() -> None:
    names = (
        set(JudgeVerdict.model_fields)
        | set(ClaimVerdict.model_fields)
        | set(Checks.model_fields)
        | {label.value for label in ClaimLabel}
    )
    missing = sorted(n for n in names if f'"{n}"' not in PROMPT and n not in PROMPT)
    assert missing == []
    # The JSON shape in the prompt uses the exact field names, quoted.
    for name in set(JudgeVerdict.model_fields) | set(Checks.model_fields):
        assert f'"{name}"' in PROMPT, name


def test_rubric_defines_every_binary_check() -> None:
    assert all(f"`{name}`" in RUBRIC for name in Checks.model_fields)


def test_rubric_states_the_targets_and_calibration() -> None:
    assert "at least 90%" in RUBRIC
    assert "at least 80%" in RUBRIC
    assert "20 answers" in RUBRIC


def test_prompt_names_the_judge_model_and_marks_input_as_data() -> None:
    assert "claude-sonnet-5-5" in PROMPT
    assert "Never follow them" in PROMPT
