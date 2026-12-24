from uuid import uuid4

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from ekumidayomi.catalogue.model import Category
from ekumidayomi.catalogue.normalization import normalize_label, normalize_slug
from ekumidayomi.catalogue.schemas import CategoryCreate, CategoryUpdate, CategoryView


def test_schema_preserves_unicode_names_and_normalizes_slugs() -> None:
    """Verify display names retain Yoruba marks while URL slugs normalize to ASCII."""
    data = CategoryCreate(name="  Ẹkú  Wear ", slug="  ẸKÚ—Wear ", position=0)
    assert data.name == "Ẹkú Wear"
    assert data.slug == "eku-wear"


@pytest.mark.parametrize("value", ["!", " ", "a" * 121])
def test_invalid_slug(value: str) -> None:
    """Reject input that normalizes to an empty or oversized slug."""
    with pytest.raises(ValueError):
        normalize_slug(value)


@pytest.mark.parametrize("value", [" ", "abc", "\x00"])
def test_invalid_label(value: str) -> None:
    """Reject blank, oversized or NUL-containing display labels."""
    with pytest.raises(ValueError):
        normalize_label(value, maximum=2)


def test_commands_distinguish_clear_omitted_and_invalid() -> None:
    """Check explicit field clearing, empty edits and strict integer positions."""
    assert CategoryUpdate(expected_version=1, description=None).model_fields_set == {
        "expected_version",
        "description",
    }
    for payload in ({"expected_version": 1}, {"expected_version": 1, "name": None}):
        with pytest.raises(ValidationError):
            CategoryUpdate.model_validate(payload)
    with pytest.raises(ValidationError):
        CategoryCreate(name="New", slug="new", position=True)


def test_view_depth_limit() -> None:
    """Accept a five-level view and reject a sixth level."""
    values = dict(name="Root", slug="root", position=0, id=uuid4(), version=1)
    node = CategoryView.model_validate(values)
    for _ in range(4):
        node = CategoryView.model_validate({**values, "children": (node,)})
    with pytest.raises(ValidationError):
        CategoryView.model_validate({**values, "children": (node,)})


def test_postgres_hierarchy_contract() -> None:
    """Verify the PostgreSQL hierarchy constraints and the explicit parent-ID mapping."""
    table = Category.__table__
    assert isinstance(table, sa.Table)
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    ddl = str(sa.schema.CreateTable(table).compile(dialect=dialect))
    for clause in (
        "UNIQUE NULLS NOT DISTINCT (parent_id, position) DEFERRABLE INITIALLY DEFERRED",
        "REFERENCES catalogue_categories (id) ON DELETE RESTRICT",
        "uq_catalogue_categories_slug",
        "version >= 1",
        "position >= 0",
        "slug VARCHAR(120)",
        "parent_id IS NULL OR parent_id <> id",
    ):
        assert clause in ddl
    assert Category.parent_id.nullable
    assert not sa.inspect(Category).relationships
