"""Ranking metrics with binary relevance.

Each function takes the ranked items a retriever returned (best first) and the set of items
that are relevant. An item counts once: a repeat of an item already seen adds nothing, so a
retriever cannot raise its score by returning the same result several times.

When nothing is relevant the metrics are undefined, and every function returns ``nan``. That
is deliberate: a question with no relevant item must not be averaged in as a zero or a one.
"""

import math
from collections.abc import Collection, Hashable, Sequence


def _check_k(k: int) -> None:
    if k < 1:
        raise ValueError(f"k must be at least 1, got {k}")


def _first_hits(
    ranked: Sequence[Hashable], relevant: Collection[Hashable], k: int
) -> list[int]:
    """Zero-based positions, within the top k, where a relevant item appears for the first time."""
    seen: set[Hashable] = set()
    positions = []
    for position, item in enumerate(ranked[:k]):
        if item in relevant and item not in seen:
            seen.add(item)
            positions.append(position)
    return positions


def recall_at_k(
    ranked: Sequence[Hashable], relevant: Collection[Hashable], k: int
) -> float:
    """Share of the relevant items that appear in the top k."""
    _check_k(k)
    if not relevant:
        return math.nan
    return len(_first_hits(ranked, relevant, k)) / len(set(relevant))


def mrr(ranked: Sequence[Hashable], relevant: Collection[Hashable]) -> float:
    """Reciprocal rank of the first relevant item: 1 / rank, or 0 when none is returned."""
    if not relevant:
        return math.nan
    positions = _first_hits(ranked, relevant, len(ranked)) if ranked else []
    return 1 / (positions[0] + 1) if positions else 0.0


def ndcg_at_k(
    ranked: Sequence[Hashable], relevant: Collection[Hashable], k: int
) -> float:
    """Normalised discounted cumulative gain at k.

    A relevant item at 1-based rank r adds 1 / log2(r + 1). The result is that sum divided by
    the best possible sum, which puts min(number relevant, k) relevant items first.
    """
    _check_k(k)
    if not relevant:
        return math.nan
    dcg = sum(
        1 / math.log2(position + 2) for position in _first_hits(ranked, relevant, k)
    )
    ideal = sum(
        1 / math.log2(position + 2) for position in range(min(len(set(relevant)), k))
    )
    return dcg / ideal
