"""Split parsed articles into overlapping, section-bounded chunks."""

from pydantic import BaseModel, Field

from ingestion.parse import Article

TOKENS_PER_WORD = 1.3
SNAP_FRACTION = 0.15  # a chunk may end early, at a sentence end in the last 15%
MIN_TAIL_WORDS = 40  # a shorter tail is merged into the previous chunk

_CLOSERS = "\"')]}”’"
_ABBREVIATIONS = frozenset(
    {
        "al.",
        "e.g.",
        "i.e.",
        "vs.",
        "fig.",
        "figs.",
        "approx.",
        "ca.",
        "dr.",
        "no.",
        "cf.",
        "etc.",
    }
)


class Chunk(BaseModel):
    pmcid: str = Field(pattern=r"^PMC\d+$")
    section_name: str
    section_title: str
    chunk_index: int = Field(ge=0)  # position within the paper
    text: str
    approx_tokens: int = Field(ge=0)


def approx_tokens(words: int) -> int:
    """Rough token count from a word count."""
    return round(words * TOKENS_PER_WORD)


def _is_sentence_end(word: str, next_word: str) -> bool:
    """True if ``word`` ends a sentence. Decimals, ``et al.``, ``e.g.`` and initials do not."""
    stripped = word.rstrip(_CLOSERS)
    if not stripped or stripped[-1] not in ".!?":
        return False
    if stripped.lower() in _ABBREVIATIONS:
        return False
    if len(stripped) == 2 and stripped[0].isalpha() and stripped[1] == ".":
        return False  # an initial such as "J."
    first = next_word.lstrip("\"'([{“‘")[:1]
    return not first.islower()


def chunk_section(
    text: str, max_tokens: int = 600, overlap_tokens: int = 100
) -> list[str]:
    """Windows of about ``max_tokens`` with ``overlap_tokens`` of overlap."""
    if not 0 <= overlap_tokens < max_tokens:
        raise ValueError("need 0 <= overlap_tokens < max_tokens")
    max_words = max(1, int(max_tokens / TOKENS_PER_WORD))
    overlap_words = int(overlap_tokens / TOKENS_PER_WORD)
    snap_words = int(SNAP_FRACTION * max_words)
    words = text.split()
    n = len(words)
    chunks: list[str] = []
    start = 0
    while start < n:
        end = min(start + max_words, n)
        if end < n:
            for i in range(end - 1, max(end - snap_words, start + 1) - 1, -1):
                if _is_sentence_end(words[i], words[i + 1]):
                    end = i + 1
                    break
            if n - end < MIN_TAIL_WORDS:
                end = n
        chunks.append(" ".join(words[start:end]))
        if end == n:
            break
        start = max(end - overlap_words, start + 1)
    return chunks


def chunk_article(article: Article) -> list[Chunk]:
    """Chunk every section of an article; no chunk crosses a section boundary."""
    chunks: list[Chunk] = []
    for section in article.sections:
        for text in chunk_section(section.text):
            chunks.append(
                Chunk(
                    pmcid=article.pmcid,
                    section_name=section.name,
                    section_title=section.title,
                    chunk_index=len(chunks),
                    text=text,
                    approx_tokens=approx_tokens(len(text.split())),
                )
            )
    return chunks
