"""Hybrid search over ``knowledge.passages``: dense, BM25 and a full-text fallback, merged by RRF.

This is the Postgres adapter for retrieval (ADR 0008). All SQL lives here; ``core`` only
holds the ``Passage`` contract that is returned.

Every branch takes ``CANDIDATES`` rows and can be limited with ``year_from``
(``knowledge.documents.pub_year >= year_from``) or with a ``SearchFilters`` (years, study types,
sections). Synonyms from ``knowledge.synonyms`` are
expanded once per question and the same expanded text feeds the embedder and BM25.
"""

import re
from collections import defaultdict
from collections.abc import Callable, Sequence
from typing import Literal

import psycopg
from core.tools import Passage, SearchFilters
from pydantic import BaseModel, ConfigDict

CANDIDATES = 25
RRF_K = 60
BM25_INDEX = "knowledge.passages_text_bm25"
Mode = Literal["dense", "bm25", "hybrid"]
Embed = Callable[[str], list[float]]

_WORD = re.compile(r"\w+")


class SearchError(RuntimeError):
    """A search request or its result is unusable."""


class Scored(BaseModel):
    """One candidate from one branch. ``score`` is larger-is-better for every branch."""

    model_config = ConfigDict(frozen=True)

    passage_id: int
    score: float


def _check(limit: int, year_from: int | None) -> None:
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    if year_from is not None and not 1000 <= year_from <= 3000:
        raise ValueError(f"year_from looks wrong: {year_from}")


def expand_query(conn: psycopg.Connection, question: str) -> str:
    """Lower-case the question and append the canonical term of each synonym it contains.

    A synonym term matches only as a whole word or phrase. A canonical term already in the
    question is not repeated.
    """
    text = " ".join(question.lower().split())
    rows = conn.execute(
        "SELECT term, canonical FROM knowledge.synonyms ORDER BY term, canonical"
    ).fetchall()
    extra: list[str] = []
    for term, canonical in rows:
        pattern = rf"(?<!\w){re.escape(term)}(?!\w)"
        if (
            re.search(pattern, text)
            and canonical not in text
            and canonical not in extra
        ):
            extra.append(canonical)
    return " ".join([text, *extra])


def _filter_clause(
    year_from: int | None, filters: SearchFilters | None = None
) -> tuple[str, list[object]]:
    """WHERE clause (or "") and its parameters for the year, study type and section limits.

    ``year_from`` and ``filters.year_from`` combine: the later year wins. Study types and
    sections match whole values, ignoring case.
    """
    conditions: list[str] = []
    params: list[object] = []
    start = year_from
    if filters is not None and filters.year_from is not None:
        start = filters.year_from if start is None else max(start, filters.year_from)
    if start is not None:
        conditions.append("d.pub_year >= %s")
        params.append(start)
    if filters is not None:
        if filters.year_to is not None:
            conditions.append("d.pub_year <= %s")
            params.append(filters.year_to)
        if filters.study_types:
            conditions.append("lower(d.study_type) = ANY(%s)")
            params.append([v.lower() for v in filters.study_types])
        if filters.sections:
            conditions.append("lower(p.section) = ANY(%s)")
            params.append([v.lower() for v in filters.sections])
    if not conditions:
        return "", []
    return "WHERE " + " AND ".join(conditions), params


def dense_search(
    conn: psycopg.Connection,
    vector: Sequence[float],
    limit: int = CANDIDATES,
    year_from: int | None = None,
    filters: SearchFilters | None = None,
) -> list[Scored]:
    """Nearest passages by cosine distance on the HNSW index. Score is 1 - distance."""
    _check(limit, year_from)
    where, params = _filter_clause(year_from, filters)
    literal = "[" + ",".join(repr(float(x)) for x in vector) + "]"
    with conn.transaction():
        conn.execute(
            "SELECT set_config('hnsw.ef_search', %s, true)", (str(max(40, limit)),)
        )
        conn.execute("SELECT set_config('hnsw.iterative_scan', 'relaxed_order', true)")
        rows = conn.execute(
            f"""
            SELECT p.passage_id, p.embedding <=> %s::vector AS distance
            FROM knowledge.passages p
            JOIN knowledge.documents d USING (document_id)
            {where}
            ORDER BY distance ASC, p.passage_id
            LIMIT %s
            """,
            [literal, *params, limit],
        ).fetchall()
    return [Scored(passage_id=r[0], score=1.0 - float(r[1])) for r in rows]


def bm25_search(
    conn: psycopg.Connection,
    text: str,
    limit: int = CANDIDATES,
    year_from: int | None = None,
    filters: SearchFilters | None = None,
) -> list[Scored]:
    """BM25 with pg_textsearch. The operator returns negative scores, so order ascending.

    The returned score is the negated operator value, so larger is better. Rows that match no
    query term come back with a score of 0; they are dropped so they cannot enter the merge.
    """
    _check(limit, year_from)
    where, params = _filter_clause(year_from, filters)
    rows = conn.execute(
        f"""
        SELECT p.passage_id, p.text <@> to_bm25query(%s, '{BM25_INDEX}') AS score
        FROM knowledge.passages p
        JOIN knowledge.documents d USING (document_id)
        {where}
        ORDER BY score ASC, p.passage_id
        LIMIT %s
        """,
        [text, *params, limit],
    ).fetchall()
    return [Scored(passage_id=r[0], score=-float(r[1])) for r in rows if r[1] < 0]


def or_tsquery(text: str) -> str:
    """Words of ``text`` joined with OR, in to_tsquery syntax. Only word characters survive."""
    seen: list[str] = []
    for word in _WORD.findall(text.lower()):
        if word not in seen:
            seen.append(word)
    return " | ".join(seen)


def fts_search(
    conn: psycopg.Connection,
    text: str,
    limit: int = CANDIDATES,
    year_from: int | None = None,
    filters: SearchFilters | None = None,
) -> list[Scored]:
    """Fallback on the GIN ``fts`` column, ranked by ts_rank_cd. Words are OR-ed together."""
    _check(limit, year_from)
    query = or_tsquery(text)
    if not query:
        return []
    where, params = _filter_clause(year_from, filters)
    clause = f"{where} AND" if where else "WHERE"
    rows = conn.execute(
        f"""
        SELECT p.passage_id, ts_rank_cd(p.fts, q.query) AS score
        FROM knowledge.passages p
        JOIN knowledge.documents d USING (document_id)
        CROSS JOIN (SELECT to_tsquery('english', %s) AS query) q
        {clause} p.fts @@ q.query
        ORDER BY score DESC, p.passage_id
        LIMIT %s
        """,
        [query, *params, limit],
    ).fetchall()
    return [Scored(passage_id=r[0], score=float(r[1])) for r in rows]


def pg_textsearch_available(conn: psycopg.Connection) -> bool:
    """True if the pg_textsearch extension is installed and the BM25 index exists."""
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_textsearch') "
        "AND to_regclass(%s) IS NOT NULL",
        (BM25_INDEX,),
    ).fetchone()
    return bool(row and row[0])


def lexical_search(
    conn: psycopg.Connection,
    text: str,
    limit: int = CANDIDATES,
    year_from: int | None = None,
    filters: SearchFilters | None = None,
) -> list[Scored]:
    """BM25, or the full-text fallback only when pg_textsearch is unavailable."""
    if pg_textsearch_available(conn):
        return bm25_search(conn, text, limit, year_from, filters)
    return fts_search(conn, text, limit, year_from, filters)


def rrf(
    ranked_lists: Sequence[Sequence[int]], k: int = RRF_K
) -> list[tuple[int, float]]:
    """Reciprocal rank fusion: score(id) = sum over lists of 1 / (k + rank), rank from 1.

    An id repeated inside one list counts once, at its best rank. Ties keep the order in
    which ids were first seen, so the result is deterministic.
    """
    if k < 0:
        raise ValueError(f"k must not be negative, got {k}")
    scores: dict[int, float] = defaultdict(float)
    for ranked in ranked_lists:
        seen: set[int] = set()
        position = 0
        for item in ranked:
            if item in seen:
                continue
            seen.add(item)
            position += 1
            scores[item] += 1.0 / (k + position)
    order = {item: i for i, item in enumerate(scores)}
    return sorted(scores.items(), key=lambda pair: (-pair[1], order[pair[0]]))


def load_passages(
    conn: psycopg.Connection, scored: Sequence[tuple[int, float]]
) -> list[Passage]:
    """Fetch rows for ``(passage_id, score)`` pairs and return Passages in the same order."""
    if not scored:
        return []
    ids = [pid for pid, _ in scored]
    rows = conn.execute(
        """
        SELECT p.passage_id, p.document_id, d.title, p.section, d.pub_year, p.text
        FROM knowledge.passages p
        JOIN knowledge.documents d USING (document_id)
        WHERE p.passage_id = ANY(%s)
        """,
        (ids,),
    ).fetchall()
    by_id = {r[0]: r for r in rows}
    passages: list[Passage] = []
    for pid, score in scored:
        row = by_id.get(pid)
        if row is None:  # deleted between the search and the fetch
            continue
        passages.append(
            Passage(
                passage_id=row[0],
                document_id=row[1],
                title=row[2],
                section=row[3],
                year=row[4],
                text=row[5],
                score=score,
            )
        )
    return passages


def existing_passages(
    conn: psycopg.Connection, passage_ids: Sequence[int]
) -> dict[int, tuple[str, str]]:
    """Map each id that exists in ``knowledge.passages`` to ``(document_id, section)``."""
    if not passage_ids:
        return {}
    rows = conn.execute(
        "SELECT passage_id, document_id, section FROM knowledge.passages "
        "WHERE passage_id = ANY(%s)",
        (list(passage_ids),),
    ).fetchall()
    return {r[0]: (r[1], r[2]) for r in rows}


def _default_embed(text: str) -> list[float]:
    from retrieval.embed import embed_query

    return embed_query(text)


Reranker = Callable[[str, Sequence[Passage], int], list[Passage]]


def _default_reranker(
    question: str, passages: Sequence[Passage], top_n: int
) -> list[Passage]:
    from retrieval.rerank import rerank as run_rerank

    return run_rerank(question, passages, top_n)


def search(
    conn: psycopg.Connection,
    question: str,
    mode: Mode = "hybrid",
    k: int = 10,
    year_from: int | None = None,
    embed: Embed | None = None,
    rerank: bool | None = None,
    candidates: int | None = None,
    reranker: Reranker | None = None,
    filters: SearchFilters | None = None,
) -> list[Passage]:
    """Run one retrieval mode and return the top ``k`` passages.

    ``score`` is cosine similarity for dense, the BM25 (or ts_rank_cd) score for lexical,
    the RRF score for hybrid and the ranker score for reranked hybrid.

    Hybrid can rerank: ``rerank`` (default: ``RERANK`` env, off) takes ``candidates``
    (default: ``RERANK_CANDIDATES`` env, 40) RRF candidates, reranks them and keeps ``k``.
    Dense and BM25 ignore both.
    """
    if not question.strip():
        raise ValueError("question must not be empty")
    _check(k, year_from)
    text = expand_query(conn, question)
    embedder = embed or _default_embed

    if mode == "dense":
        ranked = dense_search(conn, embedder(text), CANDIDATES, year_from, filters)
        pairs = [(c.passage_id, c.score) for c in ranked]
    elif mode == "bm25":
        ranked = lexical_search(conn, text, CANDIDATES, year_from, filters)
        pairs = [(c.passage_id, c.score) for c in ranked]
    else:
        from retrieval.rerank import rerank_candidates, rerank_enabled

        use_rerank = rerank_enabled() if rerank is None else rerank
        pool = CANDIDATES
        if use_rerank:
            pool = candidates if candidates is not None else rerank_candidates()
            if pool < 1:
                raise ValueError(f"candidates must be at least 1, got {pool}")
        dense = dense_search(conn, embedder(text), pool, year_from, filters)
        lexical = lexical_search(conn, text, pool, year_from, filters)
        pairs = rrf(
            [[c.passage_id for c in dense], [c.passage_id for c in lexical]], RRF_K
        )
        if use_rerank:
            pool_passages = load_passages(conn, pairs[:pool])
            return (reranker or _default_reranker)(question, pool_passages, k)
    return load_passages(conn, pairs[:k])


def hybrid_search(
    conn: psycopg.Connection,
    question: str,
    k: int = 10,
    year_from: int | None = None,
    embed: Embed | None = None,
    rerank: bool | None = None,
    candidates: int | None = None,
    reranker: Reranker | None = None,
    filters: SearchFilters | None = None,
) -> list[Passage]:
    """Dense and BM25 candidates merged with RRF (k=60), optionally reranked."""
    return search(
        conn,
        question,
        "hybrid",
        k,
        year_from,
        embed,
        rerank,
        candidates,
        reranker,
        filters,
    )
