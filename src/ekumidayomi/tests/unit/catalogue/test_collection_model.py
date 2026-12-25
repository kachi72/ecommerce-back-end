from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from ekumidayomi.catalogue import errors, schemas
from ekumidayomi.catalogue.model import Collection, CollectionProduct
from ekumidayomi.catalogue.types import collection_is_public


def test_collection_ddl() -> None:
    """Pin the FK actions, string status and deferred position constraints."""
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    for table, clauses in (
        (
            Collection.__table__,
            (
                "status VARCHAR(20)",
                "uq_catalogue_collections_slug",
                "UNIQUE (homepage_position) DEFERRABLE INITIALLY DEFERRED",
                "homepage_position >= 0",
                "publish_ends_at > publish_starts_at",
            ),
        ),
        (
            CollectionProduct.__table__,
            (
                "UNIQUE (collection_id, product_id)",
                "UNIQUE (collection_id, position) DEFERRABLE INITIALLY DEFERRED",
                "REFERENCES catalogue_collections (id) ON DELETE CASCADE",
                "REFERENCES catalogue_products (id) ON DELETE RESTRICT",
                "visible_ends_at > visible_starts_at",
            ),
        ),
    ):
        assert isinstance(table, sa.Table)
        ddl = str(sa.schema.CreateTable(table).compile(dialect=dialect))
        assert all(clause in ddl for clause in clauses)
    assert not Collection.hero_media_id.foreign_keys


def test_windows_and_inputs() -> None:
    """Cover lifecycle, inclusive starts, exclusive ends, and invalid admin input."""
    start = datetime(2030, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=1)
    assert collection_is_public("published", start, end, start)
    assert not collection_is_public("published", start, end, end)
    assert not collection_is_public("published", end, None, start)
    for status in ("draft", "archived"):
        assert not collection_is_public(status, None, None, start)
    with pytest.raises(errors.CollectionWindowError):
        schemas.CollectionSchedule(expected_version=1, starts_at=end, ends_at=start)
    with pytest.raises(ValidationError):
        schemas.CollectionMembershipInput(product_id=uuid4(), position=True, expected_version=1)
    with pytest.raises(ValidationError):
        schemas.CollectionSchedule(expected_version=1, starts_at=start.replace(tzinfo=None))
    with pytest.raises(ValidationError):
        schemas.CollectionCreate.model_validate(
            {"title": "New", "slug": "new", "hero_media_id": str(uuid4())}
        )
