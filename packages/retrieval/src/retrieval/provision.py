"""One-off setup of the MCP database role's password and the local MCP token.

Run with ``uv run python -m retrieval.provision`` after migration 005. It generates secrets,
sets the role password and appends ``MCP_DATABASE_URL`` and ``MCP_TOKEN`` to ``.env``. It
prints nothing but the names of the keys it wrote. A key that is already set is left alone.

With ``--apply`` it does the opposite for a Docker Compose setup, where ``.env`` is filled in by hand:
it sets the role password to the one already in ``MCP_DATABASE_URL`` and writes nothing.
"""

import argparse
import os
import secrets
import sys
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import psycopg
from dotenv import load_dotenv
from psycopg import sql

from retrieval.migrate import database_url

ROLE = "lifesci_mcp"
PLACEHOLDER = "CHANGE_ME"  # the value shipped in .env.example


class ProvisionError(RuntimeError):
    """The environment cannot be applied; the message names the keys, never their values."""


ENV_FILE = Path(__file__).resolve().parents[4] / ".env"


def mcp_database_url(owner_url: str, password: str, role: str = ROLE) -> str:
    """The owner's connection URL with the user and password replaced by the MCP role's."""
    parts = urlsplit(owner_url)
    host = parts.hostname or ""
    if ":" in host:  # IPv6 literal
        host = f"[{host}]"
    netloc = f"{quote(role, safe='')}:{quote(password, safe='')}@{host}"
    if parts.port is not None:
        netloc += f":{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def set_role_password(
    conn: psycopg.Connection, password: str, role: str = ROLE
) -> None:
    """ALTER ROLE ... PASSWORD. The password is bound as a literal, never logged."""
    query = sql.SQL("ALTER ROLE {} PASSWORD {}").format(
        sql.Identifier(role), sql.Literal(password)
    )
    conn.execute(query)
    conn.commit()


def append_env(path: Path, values: dict[str, str]) -> None:
    """Append ``KEY=value`` lines, starting on a new line if the file does not end in one."""
    if not values:
        return
    existing = path.read_bytes() if path.exists() else b""
    prefix = b"" if not existing or existing.endswith(b"\n") else b"\n"
    lines = "".join(f"{key}={value}\n" for key, value in values.items())
    with path.open("ab") as handle:
        handle.write(prefix + lines.encode("utf-8"))


def provision(owner_url: str, env_path: Path = ENV_FILE) -> list[str]:
    """Create what is missing and return the names of the keys written to ``env_path``."""
    written: dict[str, str] = {}
    if not os.environ.get("MCP_DATABASE_URL"):
        password = secrets.token_hex(24)
        with psycopg.connect(owner_url) as conn:
            set_role_password(conn, password)
        written["MCP_DATABASE_URL"] = mcp_database_url(owner_url, password)
    if not os.environ.get("MCP_TOKEN"):
        written["MCP_TOKEN"] = secrets.token_hex(24)
    append_env(env_path, written)
    return list(written)


def apply_environment(owner_url: str, role: str = ROLE) -> None:
    """Set the role's password to the one in MCP_DATABASE_URL (Compose: .env is filled in by hand)."""
    url = urlsplit(os.environ.get("MCP_DATABASE_URL", ""))
    password = unquote(url.password or "")
    problems: list[str] = []
    if url.username != role:
        problems.append(f"MCP_DATABASE_URL must connect as {role}")
    if not password or password == PLACEHOLDER:
        problems.append(
            f"MCP_DATABASE_URL needs a real password instead of {PLACEHOLDER}"
        )
    if os.environ.get("MCP_TOKEN", PLACEHOLDER) in ("", PLACEHOLDER):
        problems.append(f"MCP_TOKEN needs a real value instead of {PLACEHOLDER}")
    if problems:
        raise ProvisionError("; ".join(problems))
    with psycopg.connect(owner_url) as conn:
        set_role_password(conn, password, role)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Set up the MCP database role and token."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="set the role password from MCP_DATABASE_URL and write nothing (Docker Compose)",
    )
    args = parser.parse_args(argv)
    url = database_url()  # loads .env
    load_dotenv()
    if args.apply:
        try:
            apply_environment(url)
        except ProvisionError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"set the {ROLE} password from MCP_DATABASE_URL")
        return 0
    names = provision(url)
    print("wrote: " + (", ".join(names) if names else "nothing (already set)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
