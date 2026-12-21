"""Parse a PMC JATS XML article into ordered, plain-text sections."""

import copy
import re
import unicodedata
from pathlib import Path

from lxml import etree
from pydantic import BaseModel, Field

# Elements that are dropped together with everything inside them.
SKIP_TAGS = frozenset(
    {"fig", "table-wrap", "disp-formula", "supplementary-material", "ref-list"}
)
# Elements that start and end a block of text; every other element is inline.
BLOCK_TAGS = frozenset(
    {
        "p",
        "title",
        "label",
        "sec",
        "abstract",
        "list",
        "list-item",
        "boxed-text",
        "caption",
    }
)
# Abstract kinds worth keeping: the main abstract (no type or "structured") and key points
# or highlights. Teaser, graphical, toc and web-summary blurbs are dropped.
KEPT_ABSTRACT_TYPES = frozenset({None, "structured", "key-points", "highlights"})

SECTION_NAMES = {
    "abstract": "abstract",
    "introduction": "introduction",
    "background": "introduction",
    "main": "introduction",
    "methods": "methods",
    "materials and methods": "methods",
    "research design and methods": "methods",
    "results": "results",
    "discussion": "discussion",
    "conclusion": "conclusions",
    "conclusions": "conclusions",
}
OTHER = "other"

_NUMBERING = re.compile(r"^\s*(?:\d+(?:\.\d+)*\.?|[ivxlc]+\.)\s+", re.IGNORECASE)
_WHITESPACE = re.compile(r"\s+")


class Section(BaseModel):
    name: (
        str  # normalised: introduction, methods, results, discussion, conclusions, ...
    )
    title: str  # the title as written in the paper
    text: str  # plain text, one block (paragraph or subsection title) per line


class Article(BaseModel):
    pmcid: str = Field(pattern=r"^PMC\d+$")
    title: str
    sections: list[Section]

    @property
    def full_text(self) -> str:
        return "\n\n".join(section.text for section in self.sections)


def normalise_text(text: str) -> str:
    """NFC, every Unicode space (thin, no-break, ...) to a plain space, runs collapsed."""
    text = unicodedata.normalize("NFC", text)
    text = "".join(" " if unicodedata.category(c) == "Zs" else c for c in text)
    return _WHITESPACE.sub(" ", text).strip()


def normalise_section_name(title: str) -> str:
    """Map a section title to a standard name, or ``other``."""
    key = _NUMBERING.sub("", title).strip().rstrip(".:").strip().lower()
    return SECTION_NAMES.get(_WHITESPACE.sub(" ", key), OTHER)


def _tag(element: etree._Element) -> str | None:
    """The tag name, or None for comments and processing instructions."""
    tag = element.tag
    return tag if isinstance(tag, str) else None


def _blocks(element: etree._Element, *, skip_own_title: bool = False) -> list[str]:
    """Text blocks of an element, in document order, with skipped elements removed."""
    blocks: list[str] = []
    buffer: list[str] = []

    def flush() -> None:
        block = normalise_text("".join(buffer))
        buffer.clear()
        if block:
            blocks.append(block)

    def walk(node: etree._Element, own_title_skipped: bool) -> None:
        if node.text:
            buffer.append(node.text)
        for child in node:
            tag = _tag(child)
            drop = tag is None or tag in SKIP_TAGS
            if (
                tag == "title"
                and skip_own_title
                and node is element
                and not own_title_skipped
            ):
                drop, own_title_skipped = True, True
            if not drop:
                block = tag in BLOCK_TAGS
                if block:
                    flush()
                walk(child, True)
                if block:
                    flush()
            if (
                child.tail
            ):  # the tail belongs to the parent, even when the child is dropped
                buffer.append(child.tail)

    walk(element, False)
    flush()
    return blocks


def element_text(element: etree._Element) -> str:
    """Flattened text of one element: inline markup stripped, skip rules applied."""
    return normalise_text(" ".join(_blocks(element)))


def _section(title: str, blocks: list[str], name: str | None = None) -> Section | None:
    if not blocks:
        return None
    return Section(
        name=name or normalise_section_name(title), title=title, text="\n".join(blocks)
    )


def _own_title(element: etree._Element) -> str:
    title = element.find("title")
    return element_text(title) if title is not None else ""


def _abstract_sections(front: etree._Element) -> list[Section]:
    sections = []
    for abstract in front.iterfind("article-meta/abstract"):
        if abstract.get("abstract-type") not in KEPT_ABSTRACT_TYPES:
            continue
        section = _section(
            _own_title(abstract) or "Abstract",
            _blocks(abstract, skip_own_title=True),
            name="abstract",
        )
        if section:
            sections.append(section)
    return sections


def _body_sections(body: etree._Element) -> list[Section]:
    sections: list[Section] = []
    loose = etree.Element("body")  # holds runs of content that sit outside any <sec>

    def close_loose() -> None:
        section = _section("Body", _blocks(loose), name=OTHER)
        if section:
            sections.append(section)
        loose.clear()

    for child in body:
        if _tag(child) == "sec":
            close_loose()
            section = _section(_own_title(child), _blocks(child, skip_own_title=True))
            if section:
                sections.append(section)
        elif _tag(child) is not None and _tag(child) not in SKIP_TAGS:
            loose.append(copy.deepcopy(child))  # deepcopy keeps the tail
    close_loose()
    return sections


def _pmcid(front: etree._Element, path: Path) -> str:
    for article_id in front.iterfind("article-meta/article-id"):
        if article_id.get("pub-id-type") == "pmcid" and article_id.text:
            digits = re.sub(r"\D", "", article_id.text)
            if digits:
                return f"PMC{digits}"
    return path.stem


def parse_article(path: Path) -> Article:
    """Parse a PMC JATS XML file. The DTD is never loaded and nothing touches the network."""
    parser = etree.XMLParser(
        load_dtd=False, no_network=True, resolve_entities=False, remove_comments=True
    )
    root = etree.parse(str(path), parser).getroot()
    front = root.find("front")
    if front is None:
        raise ValueError(f"{path.name}: no <front> element")
    title_element = front.find("article-meta/title-group/article-title")
    sections = _abstract_sections(front)
    body = root.find("body")  # by tag name: <body> may carry attributes such as id
    if body is not None:
        sections.extend(_body_sections(body))
    return Article(
        pmcid=_pmcid(front, path),
        title=element_text(title_element) if title_element is not None else "",
        sections=sections,
    )
