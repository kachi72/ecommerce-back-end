from uuid import uuid4

import pytest
import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from ekumidayomi.catalogue import errors, schemas
from ekumidayomi.catalogue.model import Product, ProductCategory, ProductSlugAlias, ProductTag, Tag


def test_product_constraints() -> None:
    """Compile the real metadata against PostgreSQL and pin the storage contract."""
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    table = Product.__table__
    assert isinstance(table, sa.Table)
    ddl = str(sa.schema.CreateTable(table).compile(dialect=dialect))
    for clause in (
        "status VARCHAR(20)",
        "ck_catalogue_products_archive_state",
        "publish_starts_at < publish_ends_at",
        "version > 0",
        "uq_catalogue_products_slug",
    ):
        assert clause in ddl
    assert not any(isinstance(column.type, (sa.JSON, sa.Enum)) for column in table.columns)
    for model, actions in (
        (ProductSlugAlias, ["RESTRICT"]),
        (ProductCategory, ["RESTRICT", "RESTRICT"]),
        (ProductTag, ["CASCADE", "RESTRICT"]),
        (Tag, []),
    ):
        related = model.__table__
        assert isinstance(related, sa.Table)
        assert sorted(str(fk.ondelete) for fk in related.foreign_key_constraints) == actions
    assignment = ProductCategory.__table__
    assert isinstance(assignment, sa.Table)
    index = next(index for index in assignment.indexes if index.unique)
    assert "WHERE is_primary" in str(sa.schema.CreateIndex(index).compile(dialect=dialect))


def test_product_inputs() -> None:
    """Check country membership, normalized tags, field limits and distinct category IDs."""
    assert schemas.ProductTags(labels=("  Summer   Edit ",)).labels == ("Summer Edit",)
    with pytest.raises(ValidationError):
        schemas.ProductTags(labels=("Summer", "summer"))
    with pytest.raises(ValidationError):
        schemas.ProductEdit(expected_version=1, seo_title="x" * 71)
    assert (
        schemas.ProductEdit(expected_version=1, country_of_manufacture="NG").country_of_manufacture
        == "NG"
    )
    with pytest.raises(errors.ProductCountryError):
        schemas.ProductEdit(expected_version=1, country_of_manufacture="ZZ")
    key = uuid4()
    with pytest.raises(errors.ProductPrimaryCategoryRequiredError):
        schemas.ProductCategories()
    with pytest.raises(errors.ProductDuplicateCategoryError):
        schemas.ProductCategories(primary=key, secondary=(key,))
