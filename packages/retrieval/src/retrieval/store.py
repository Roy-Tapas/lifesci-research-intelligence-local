"""Lookups in ``knowledge`` for the MCP tools: metadata, sections, related articles, citations.

All SQL for these tools lives here (ADR 0008); the MCP service only calls these functions.
Every function is read-only. Text that comes back is untrusted data.
"""

import psycopg
from core.tools import ArticleMetadata, CitationCheck, SectionPassage, SectionText

# Related articles are ranked over this many nearest passages, then reduced to documents.
RELATED_PASSAGES = 200


class StoreError(ValueError):
    """A request names something that does not exist, for example a bad ``start_after``."""


def _metadata(row: tuple[object, ...]) -> ArticleMetadata:
    return ArticleMetadata.model_validate(
        {
            "pmcid": row[0],
            "version": row[1],
            "license": row[2],
            "title": row[3],
            "doi": row[4],
            "year": row[5],
            "journal": row[6],
        }
    )


_METADATA_COLUMNS = (
    "d.document_id, d.version, d.license, d.title, d.doi, d.pub_year, d.journal"
)


def get_article_metadata(
    conn: psycopg.Connection, pmcid: str
) -> ArticleMetadata | None:
    """Metadata of one article, or None if it is not in the corpus."""
    row = conn.execute(
        f"SELECT {_METADATA_COLUMNS} FROM knowledge.documents d WHERE d.document_id = %s",
        (pmcid,),
    ).fetchone()
    return None if row is None else _metadata(row)


def get_article_section(
    conn: psycopg.Connection,
    pmcid: str,
    section: str,
    max_chars: int = 8000,
    start_after: int | None = None,
) -> SectionText | None:
    """Whole passages of one section in document order, with texts totalling <= ``max_chars``.

    ``truncated`` is True if later passages were left out; call again with ``start_after`` set
    to the last returned passage id. A passage is never cut. Returns None if the article has no
    such section. Raises ``StoreError`` if ``start_after`` is not a passage of this section.
    """
    rows = conn.execute(
        """
        SELECT passage_id, text FROM knowledge.passages
        WHERE document_id = %s AND lower(section) = lower(%s)
        ORDER BY ordinal, passage_id
        """,
        (pmcid, section),
    ).fetchall()
    if not rows:
        return None
    if start_after is not None:
        ids = [r[0] for r in rows]
        if start_after not in ids:
            raise StoreError(
                f"start_after {start_after} is not a passage of {pmcid} {section}"
            )
        rows = rows[ids.index(start_after) + 1 :]
    passages: list[SectionPassage] = []
    total = 0
    truncated = False
    for passage_id, text in rows:
        if total + len(text) > max_chars:
            truncated = True
            break
        passages.append(SectionPassage(passage_id=passage_id, text=text))
        total += len(text)
    return SectionText(
        pmcid=pmcid, section=section, passages=passages, truncated=truncated
    )


def get_related_articles(
    conn: psycopg.Connection, pmcid: str, limit: int = 5
) -> list[ArticleMetadata] | None:
    """Other articles closest to this one, or None if the article is not in the corpus.

    Closeness is cosine distance between the article's mean passage embedding and the
    passages of other articles; an article ranks by its nearest passage. An article with no
    embedded passages has no related articles.
    """
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    if get_article_metadata(conn, pmcid) is None:
        return None
    rows = conn.execute(
        f"""
        WITH centre AS (
            SELECT avg(embedding) AS v FROM knowledge.passages
            WHERE document_id = %(pmcid)s AND embedding IS NOT NULL
        ),
        nearest AS (
            SELECT p.document_id, p.embedding <=> c.v AS distance
            FROM knowledge.passages p, centre c
            WHERE p.document_id <> %(pmcid)s AND p.embedding IS NOT NULL AND c.v IS NOT NULL
            ORDER BY p.embedding <=> c.v
            LIMIT %(passages)s
        ),
        ranked AS (
            SELECT document_id, min(distance) AS distance FROM nearest GROUP BY document_id
        )
        SELECT {_METADATA_COLUMNS}
        FROM ranked r JOIN knowledge.documents d USING (document_id)
        ORDER BY r.distance, d.document_id
        LIMIT %(limit)s
        """,
        {"pmcid": pmcid, "passages": RELATED_PASSAGES, "limit": limit},
    ).fetchall()
    return [_metadata(r) for r in rows]


def check_citation(conn: psycopg.Connection, passage_id: int) -> CitationCheck:
    """Existence and provenance of a passage. Says nothing about whether a claim is supported."""
    row = conn.execute(
        """
        SELECT p.document_id, p.section, d.license
        FROM knowledge.passages p JOIN knowledge.documents d USING (document_id)
        WHERE p.passage_id = %s
        """,
        (passage_id,),
    ).fetchone()
    if row is None:
        return CitationCheck(exists=False)
    return CitationCheck(
        exists=True, document_id=row[0], section=row[1], license=row[2]
    )
