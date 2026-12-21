"""Enforces the import rule for core. See docs/adr/0008-ports-and-adapters.md."""

import ast
from pathlib import Path

import core
import pytest

ALLOWED = {
    # Standard library, for typing and data only.
    "collections",
    "datetime",
    "decimal",
    "enum",
    "typing",
    "re",  # pure text matching for the answer tags
    "unicodedata",  # pure text normalisation for the G6 quote check
    "uuid",
    # Third party and self.
    "pydantic",
    "core",
}

CORE_FILES = sorted(Path(core.__file__).parent.rglob("*.py"))


def imported_roots(source: str) -> set[str]:
    """Return the top-level package of every import in source, at any depth."""
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots |= {alias.name.split(".")[0] for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                roots.add("core")
            elif node.module:
                roots.add(node.module.split(".")[0])
    return roots


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import asyncpg", {"asyncpg"}),
        ("import google.cloud.storage as gcs", {"google"}),
        ("from fastapi.responses import Response", {"fastapi"}),
        ("from . import contracts", {"core"}),
        ("def f():\n    import anthropic", {"anthropic"}),
        ("import uuid, mcp", {"uuid", "mcp"}),
        ("x = 1", set()),
    ],
)
def test_imported_roots(source: str, expected: set[str]) -> None:
    assert imported_roots(source) == expected


def test_core_files_are_found() -> None:
    assert {"contracts.py", "ports.py", "tools.py"} <= {
        path.name for path in CORE_FILES
    }


@pytest.mark.parametrize("path", CORE_FILES, ids=lambda path: path.name)
def test_core_imports_only_allowed_packages(path: Path) -> None:
    forbidden = imported_roots(path.read_text(encoding="utf-8")) - ALLOWED
    assert not forbidden, f"{path.name} imports {sorted(forbidden)}; see ADR 0008"
