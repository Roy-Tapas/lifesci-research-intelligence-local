"""Metric tests. Every expected number below is worked out by hand in the comment above it."""

import math

import pytest
from evals.metrics import mrr, ndcg_at_k, recall_at_k

# Reference values used in the hand calculations:
#   1 / log2(2) = 1.0      1 / log2(3) = 0.63093      1 / log2(4) = 0.5      1 / log2(5) = 0.43068


def test_single_relevant_item_at_rank_two() -> None:
    ranked, relevant = [5, 3, 9], {3}
    # Recall@1: the top item is 5, so 0 of 1 relevant items found -> 0.
    assert recall_at_k(ranked, relevant, 1) == 0.0
    # Recall@2 and @3: item 3 is at rank 2 -> 1 of 1 found -> 1.
    assert recall_at_k(ranked, relevant, 2) == 1.0
    assert recall_at_k(ranked, relevant, 3) == 1.0
    # MRR: first relevant item is at rank 2 -> 1/2.
    assert mrr(ranked, relevant) == 0.5
    # nDCG@3: DCG = 1/log2(2+1) = 0.63093. Ideal puts the one relevant item first = 1/log2(2) = 1.
    # nDCG = 0.63093 / 1 = 0.63093.
    assert ndcg_at_k(ranked, relevant, 3) == pytest.approx(0.63093, abs=1e-5)
    # nDCG@1: the relevant item is outside the top 1 -> DCG 0 -> 0.
    assert ndcg_at_k(ranked, relevant, 1) == 0.0


def test_two_relevant_items_ranks_one_and_three() -> None:
    ranked, relevant = [1, 2, 3, 4], {1, 3}
    # Recall@2: only item 1 is in the top 2 -> 1 of 2 -> 0.5.  Recall@4: both -> 1.
    assert recall_at_k(ranked, relevant, 2) == 0.5
    assert recall_at_k(ranked, relevant, 4) == 1.0
    # MRR: the first relevant item is at rank 1 -> 1.
    assert mrr(ranked, relevant) == 1.0
    # nDCG@4: DCG = 1/log2(2) + 1/log2(4) = 1 + 0.5 = 1.5.
    # Ideal = 1/log2(2) + 1/log2(3) = 1 + 0.63093 = 1.63093.  nDCG = 1.5 / 1.63093 = 0.91972.
    assert ndcg_at_k(ranked, relevant, 4) == pytest.approx(0.91972, abs=1e-5)
    # nDCG@2: DCG = 1; ideal for 2 relevant items = 1.63093 -> 0.61315.
    assert ndcg_at_k(ranked, relevant, 2) == pytest.approx(0.61315, abs=1e-5)


def test_more_relevant_items_than_k() -> None:
    ranked, relevant = [1, 2, 3], {1, 2, 3, 4}
    # Recall@3: 3 of the 4 relevant items are found -> 0.75.
    assert recall_at_k(ranked, relevant, 3) == 0.75
    # nDCG@3: DCG = 1 + 0.63093 + 0.5 = 2.13093. Only 3 places exist, so the ideal is the same sum
    # (min(4, 3) = 3 relevant items first) -> nDCG = 1.
    assert ndcg_at_k(ranked, relevant, 3) == pytest.approx(1.0)


def test_perfect_ranking_scores_one_everywhere() -> None:
    ranked, relevant = ["a", "b", "x"], {"a", "b"}
    # Both relevant items are first: recall 1, MRR 1, and DCG equals the ideal DCG -> nDCG 1.
    assert recall_at_k(ranked, relevant, 2) == 1.0
    assert mrr(ranked, relevant) == 1.0
    assert ndcg_at_k(ranked, relevant, 3) == pytest.approx(1.0)


def test_no_relevant_item_returned_scores_zero() -> None:
    ranked, relevant = [7, 8, 9], {1}
    # Nothing relevant appears: recall 0, MRR 0 (no first hit), DCG 0 -> nDCG 0.
    assert recall_at_k(ranked, relevant, 3) == 0.0
    assert mrr(ranked, relevant) == 0.0
    assert ndcg_at_k(ranked, relevant, 3) == 0.0


def test_empty_ranking_scores_zero() -> None:
    assert recall_at_k([], {1}, 5) == 0.0
    assert mrr([], {1}) == 0.0
    assert ndcg_at_k([], {1}, 5) == 0.0


def test_repeating_a_relevant_item_adds_nothing() -> None:
    ranked, relevant = [3, 3, 3], {3}
    # Only the first occurrence counts: recall 1, MRR 1, DCG = 1 = ideal -> nDCG 1, never above 1.
    assert recall_at_k(ranked, relevant, 3) == 1.0
    assert mrr(ranked, relevant) == 1.0
    assert ndcg_at_k(ranked, relevant, 3) == pytest.approx(1.0)


def test_relevant_item_listed_twice_in_the_relevant_set_counts_once() -> None:
    # A list with a repeat is treated as the set {3, 4}: 1 of 2 found -> 0.5.
    assert recall_at_k([3, 9], [3, 3, 4], 2) == 0.5


def test_nothing_relevant_gives_nan() -> None:
    assert math.isnan(recall_at_k([1, 2], set(), 2))
    assert math.isnan(mrr([1, 2], set()))
    assert math.isnan(ndcg_at_k([1, 2], set(), 2))


@pytest.mark.parametrize("k", [0, -1])
def test_k_must_be_positive(k: int) -> None:
    with pytest.raises(ValueError, match="k must be at least 1"):
        recall_at_k([1], {1}, k)
    with pytest.raises(ValueError, match="k must be at least 1"):
        ndcg_at_k([1], {1}, k)


def test_items_after_k_are_ignored() -> None:
    # The relevant item is at rank 3, outside the top 2, so both cut-off metrics give 0.
    assert recall_at_k([1, 2, 3], {3}, 2) == 0.0
    assert ndcg_at_k([1, 2, 3], {3}, 2) == 0.0
    # MRR is not cut off: it looks at the whole list -> 1/3.
    assert mrr([1, 2, 3], {3}) == pytest.approx(1 / 3)
