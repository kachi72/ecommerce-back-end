"""Autogenerate a migration using its sequence number as the revision ID."""

import os
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory


def generate_revision(message: str) -> None:
    """Number the next file in this checkout and autogenerate its schema operations."""
    migrations = Path(__file__).resolve().parent
    config = Config(migrations.parent / "alembic.ini")
    lock = migrations / ".generate-revision.lock"
    try:
        lock.mkdir()
    except FileExistsError:
        raise SystemExit(
            f"Migration generation is locked. If the previous process stopped, remove {lock}."
        ) from None
    try:
        scripts = ScriptDirectory.from_config(config)
        next_number = 1 + sum(1 for _ in scripts.walk_revisions(head="head"))
        command.revision(config, message=message, autogenerate=True, rev_id=f"{next_number:03d}")
    finally:
        lock.rmdir()


if __name__ == "__main__":
    generate_revision(os.environ["MIGRATION_MESSAGE"])
