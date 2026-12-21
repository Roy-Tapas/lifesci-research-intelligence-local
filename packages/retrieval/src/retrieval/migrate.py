"""Apply db/migrations/*.sql in filename order, once each, with checksum protection.

Each file runs in its own transaction together with its schema_migrations record, so a
failed file leaves no trace. A file that was applied and has since changed is an error.
"""

import hashlib
import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from pydantic import BaseModel

MIGRATIONS_DIR = Path(__file__).resolve().parents[4] / "db" / "migrations"
# Arbitrary constant: serializes concurrent runners.
LOCK_KEY = 4_200_402

CREATE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS public.schema_migrations (
    name        text        PRIMARY KEY,
    checksum    text        NOT NULL,
    applied_at  timestamptz NOT NULL DEFAULT now()
)
"""


class MigrationChecksumError(RuntimeError):
    """An applied migration file no longer matches the checksum recorded for it."""


class Migration(BaseModel):
    name: str
    sql: str
    checksum: str


class MigrationResult(BaseModel):
    applied: list[str] = []
    skipped: list[str] = []


def checksum_of(data: bytes) -> str:
    """SHA-256 of the file with CRLF and CR line endings read as LF, so a checkout's
    line-ending setting cannot change it."""
    normalised = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(normalised).hexdigest()


def load_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    """Read *.sql files in filename order."""
    migrations: list[Migration] = []
    for path in sorted(directory.glob("*.sql"), key=lambda p: p.name):
        data = path.read_bytes()
        migrations.append(
            Migration(
                name=path.name, sql=data.decode("utf-8"), checksum=checksum_of(data)
            )
        )
    return migrations


def database_url() -> str:
    """Return DATABASE_URL from the environment, loading .env first. Never logs it."""
    load_dotenv()
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set; see .env.example")
    return url


def migrate(conn: psycopg.Connection, migrations: list[Migration]) -> MigrationResult:
    """Apply pending migrations. The connection must not be in autocommit mode."""
    result = MigrationResult()
    conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
    conn.commit()
    try:
        conn.execute(CREATE_TABLE_SQL)
        conn.commit()
        rows = conn.execute(
            "SELECT name, checksum FROM public.schema_migrations"
        ).fetchall()
        recorded = {name: checksum for name, checksum in rows}
        conn.commit()
        # Verify every applied file first, so a changed file stops the run before anything new.
        for m in migrations:
            if m.name in recorded and recorded[m.name] != m.checksum:
                raise MigrationChecksumError(
                    f"{m.name} was applied with checksum {recorded[m.name][:12]} "
                    f"but now has {m.checksum[:12]}; applied migrations must not change"
                )
        for m in migrations:
            if m.name in recorded:
                result.skipped.append(m.name)
                continue
            try:
                conn.execute(m.sql.encode("utf-8"))  # type: ignore[call-overload]
                conn.execute(
                    "INSERT INTO public.schema_migrations (name, checksum) VALUES (%s, %s)",
                    (m.name, m.checksum),
                )
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
            result.applied.append(m.name)
    finally:
        conn.rollback()
        conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK_KEY,))
        conn.commit()
    return result


def main() -> int:
    with psycopg.connect(database_url()) as conn:
        result = migrate(conn, load_migrations())
    for name in result.applied:
        print(f"applied  {name}")
    for name in result.skipped:
        print(f"skipped  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
