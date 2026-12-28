from __future__ import annotations

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ekumidayomi.catalogue.search import search_vector
from ekumidayomi.db.base import ArchivedAtMixin, Base, TimestampMixin, UUIDPrimaryKeyMixin


class Category(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Store a category with its parent, sibling position and optimistic version."""

    __tablename__ = "catalogue_categories"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["catalogue_categories.id"],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("slug"),
        sa.UniqueConstraint(
            "parent_id",
            "position",
            deferrable=True,
            initially="DEFERRED",
            postgresql_nulls_not_distinct=True,
        ),
        sa.CheckConstraint("position >= 0", name="position_non_negative"),
        sa.CheckConstraint("version >= 1", name="version_positive"),
        sa.CheckConstraint("parent_id IS NULL OR parent_id <> id", name="not_own_parent"),
        sa.Index(None, "parent_id", "is_active", "position"),
    )

    parent_id: Mapped[UUID | None] = mapped_column(sa.UUID(as_uuid=True), nullable=True)
    slug: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(sa.String(1000), nullable=True)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean,
        nullable=False,
        default=True,
        server_default=sa.true(),
    )
    is_navigation_visible: Mapped[bool] = mapped_column(
        sa.Boolean,
        nullable=False,
        default=True,
        server_default=sa.true(),
    )
    version: Mapped[int] = mapped_column(
        sa.Integer,
        nullable=False,
        default=1,
        server_default="1",
    )


class Product(UUIDPrimaryKeyMixin, TimestampMixin, ArchivedAtMixin, Base):
    """A garment's durable merchandising identity and publication state."""

    __tablename__ = "catalogue_products"
    __table_args__ = (
        sa.UniqueConstraint("slug"),
        sa.CheckConstraint("version > 0", name="version_positive"),
        sa.CheckConstraint("publish_starts_at < publish_ends_at", name="window_order"),
        sa.CheckConstraint("country_of_manufacture ~ '^[A-Z]{2}$'", name="country_format"),
        sa.CheckConstraint(
            "(status = 'archived') = (archived_at IS NOT NULL)", name="archive_state"
        ),
        sa.Index(None, "status", "publish_starts_at", "publish_ends_at"),
        sa.Index(None, "season", "audience"),
    )

    slug: Mapped[str] = mapped_column(sa.String(160))
    name: Mapped[str] = mapped_column(sa.String(180))
    short_description: Mapped[str] = mapped_column(sa.String(320))
    description: Mapped[str] = mapped_column(sa.Text)
    status: Mapped[str] = mapped_column(sa.String(20), default="draft", server_default="draft")
    material: Mapped[str | None] = mapped_column(sa.String(500))
    care_instructions: Mapped[str | None] = mapped_column(sa.String(1000))
    fit_notes: Mapped[str | None] = mapped_column(sa.String(500))
    size_guide_reference: Mapped[str | None] = mapped_column(sa.String(160))
    model_measurements: Mapped[str | None] = mapped_column(sa.String(500))
    model_wears: Mapped[str | None] = mapped_column(sa.String(80))
    country_of_manufacture: Mapped[str | None] = mapped_column(sa.String(2))
    season: Mapped[str | None] = mapped_column(sa.String(80))
    audience: Mapped[str | None] = mapped_column(sa.String(80))
    seo_title: Mapped[str | None] = mapped_column(sa.String(70))
    seo_description: Mapped[str | None] = mapped_column(sa.String(170))
    is_new: Mapped[bool] = mapped_column(sa.Boolean, default=False, server_default=sa.false())
    is_limited: Mapped[bool] = mapped_column(sa.Boolean, default=False, server_default=sa.false())
    is_exclusive: Mapped[bool] = mapped_column(sa.Boolean, default=False, server_default=sa.false())
    publish_starts_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    publish_ends_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    version: Mapped[int] = mapped_column(sa.Integer, default=1, server_default="1")


class ProductSlugAlias(UUIDPrimaryKeyMixin, Base):
    """Reserve a former canonical slug for redirects to its product."""

    __tablename__ = "catalogue_product_slug_aliases"
    __table_args__ = (
        sa.ForeignKeyConstraint(["product_id"], ["catalogue_products.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("slug"),
    )

    product_id: Mapped[UUID] = mapped_column(sa.UUID)
    slug: Mapped[str] = mapped_column(sa.String(160))
    created_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), server_default=sa.func.now()
    )


class ProductCategory(Base):
    """Assign a product to an ordered category, marking one assignment primary."""

    __tablename__ = "catalogue_product_categories"
    __table_args__ = (
        sa.ForeignKeyConstraint(["product_id"], ["catalogue_products.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["category_id"], ["catalogue_categories.id"], ondelete="RESTRICT"),
        sa.CheckConstraint("position >= 0", name="position_non_negative"),
        sa.UniqueConstraint("product_id", "position"),
        sa.Index(None, "product_id", unique=True, postgresql_where=sa.text("is_primary")),
        sa.Index(None, "category_id", "product_id"),
    )

    product_id: Mapped[UUID] = mapped_column(sa.UUID, primary_key=True)
    category_id: Mapped[UUID] = mapped_column(sa.UUID, primary_key=True)
    position: Mapped[int] = mapped_column(sa.Integer)
    is_primary: Mapped[bool] = mapped_column(sa.Boolean)


class Tag(UUIDPrimaryKeyMixin, Base):
    """Keep one display label for a normalized tag name."""

    __tablename__ = "catalogue_tags"
    __table_args__ = (sa.UniqueConstraint("name"),)

    name: Mapped[str] = mapped_column(sa.String(64))
    label: Mapped[str] = mapped_column(sa.String(64))


class ProductTag(Base):
    """Associate a product with a reusable tag."""

    __tablename__ = "catalogue_product_tags"
    __table_args__ = (
        sa.ForeignKeyConstraint(["product_id"], ["catalogue_products.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tag_id"], ["catalogue_tags.id"], ondelete="RESTRICT"),
    )

    product_id: Mapped[UUID] = mapped_column(sa.UUID, primary_key=True)
    tag_id: Mapped[UUID] = mapped_column(sa.UUID, primary_key=True)


class Collection(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A flat editorial grouping with a publication window and optional homepage slot."""

    __tablename__ = "catalogue_collections"
    __table_args__ = (
        sa.UniqueConstraint("slug"),
        sa.UniqueConstraint(
            "homepage_position",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.CheckConstraint(
            "homepage_position IS NULL OR homepage_position >= 0",
            name="homepage_position_non_negative",
        ),
        sa.CheckConstraint("version >= 1", name="version_positive"),
        sa.CheckConstraint(
            "publish_ends_at > publish_starts_at",
            name="publication_window_ordered",
        ),
        sa.Index(None, "status", "publish_starts_at", "publish_ends_at"),
    )

    slug: Mapped[str] = mapped_column(sa.String(120), nullable=False)
    title: Mapped[str] = mapped_column(sa.String(160), nullable=False)
    short_description: Mapped[str | None] = mapped_column(sa.String(300), nullable=True)
    description: Mapped[str | None] = mapped_column(sa.Text, nullable=True)
    status: Mapped[str] = mapped_column(
        sa.String(20), nullable=False, default="draft", server_default="draft"
    )
    publish_starts_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    publish_ends_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    homepage_position: Mapped[int | None] = mapped_column(sa.Integer)
    hero_media_id: Mapped[UUID | None] = mapped_column(sa.UUID(as_uuid=True))
    version: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1, server_default="1")


class CollectionProduct(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """One ordered, optionally scheduled product placement within a collection."""

    __tablename__ = "catalogue_collection_products"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["collection_id"], ["catalogue_collections.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["product_id"], ["catalogue_products.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("collection_id", "product_id"),
        sa.UniqueConstraint(
            "collection_id",
            "position",
            deferrable=True,
            initially="DEFERRED",
        ),
        sa.CheckConstraint("position >= 0", name="position_non_negative"),
        sa.CheckConstraint(
            "visible_ends_at > visible_starts_at",
            name="visibility_window_ordered",
        ),
        sa.Index(None, "collection_id", "visible_starts_at", "visible_ends_at"),
    )

    collection_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    product_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    visible_starts_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    visible_ends_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))


class ProductOption(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Define an ordered choice, such as size or colour, for one product."""

    __tablename__ = "catalogue_product_options"
    __table_args__ = (
        sa.ForeignKeyConstraint(["product_id"], ["catalogue_products.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("product_id", "id"),
        sa.UniqueConstraint("product_id", "normalized_name"),
        sa.UniqueConstraint("product_id", "position", deferrable=True, initially="DEFERRED"),
        sa.CheckConstraint("position >= 0", name="position_non_negative"),
    )

    product_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    normalized_name: Mapped[str] = mapped_column(sa.String(80), nullable=False)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)


class ProductOptionValue(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Store an ordered option value, such as Medium or Navy, with an optional colour swatch."""

    __tablename__ = "catalogue_product_option_values"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["product_id", "option_id"],
            ["catalogue_product_options.product_id", "catalogue_product_options.id"],
            ondelete="CASCADE",
        ),
        sa.UniqueConstraint("product_id", "option_id", "id"),
        sa.UniqueConstraint("option_id", "normalized_value"),
        sa.UniqueConstraint("option_id", "position", deferrable=True, initially="DEFERRED"),
        sa.CheckConstraint("position >= 0", name="position_non_negative"),
        sa.CheckConstraint(
            "swatch_hex IS NULL OR swatch_hex ~ '^#[0-9A-F]{6}$'",
            name="swatch_hex_format",
        ),
    )

    product_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    option_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    value: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    normalized_value: Mapped[str] = mapped_column(sa.String(100), nullable=False)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    swatch_hex: Mapped[str | None] = mapped_column(sa.String(7))
    swatch_media_id: Mapped[UUID | None] = mapped_column(sa.UUID(as_uuid=True))


class ProductVariant(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Identify a sellable product configuration by its global SKU and per-product combination."""

    __tablename__ = "catalogue_product_variants"
    __table_args__ = (
        sa.ForeignKeyConstraint(["product_id"], ["catalogue_products.id"], ondelete="RESTRICT"),
        sa.UniqueConstraint("product_id", "id"),
        sa.UniqueConstraint("sku"),
        sa.UniqueConstraint("product_id", "combination_key"),
        sa.UniqueConstraint("product_id", "position", deferrable=True, initially="DEFERRED"),
        sa.CheckConstraint("position >= 0", name="position_non_negative"),
        sa.CheckConstraint("version >= 1", name="version_positive"),
        sa.Index(None, "product_id", "is_active", "position"),
    )

    product_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    sku: Mapped[str] = mapped_column(sa.String(64), nullable=False)
    name: Mapped[str | None] = mapped_column(sa.String(160))
    combination_key: Mapped[str] = mapped_column(sa.String(1400), nullable=False)
    position: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    is_active: Mapped[bool] = mapped_column(
        sa.Boolean, nullable=False, default=True, server_default=sa.true()
    )
    version: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=1, server_default="1")


class VariantOptionValue(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Link a variant to one selected value for an option belonging to the same product."""

    __tablename__ = "catalogue_variant_option_values"
    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["product_id", "variant_id"],
            ["catalogue_product_variants.product_id", "catalogue_product_variants.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["product_id", "option_id", "value_id"],
            [
                "catalogue_product_option_values.product_id",
                "catalogue_product_option_values.option_id",
                "catalogue_product_option_values.id",
            ],
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("variant_id", "option_id"),
        sa.UniqueConstraint("variant_id", "value_id"),
    )

    product_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    variant_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    option_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)
    value_id: Mapped[UUID] = mapped_column(sa.UUID(as_uuid=True), nullable=False)


for _table, _columns in (
    (Base.metadata.tables[Product.__tablename__], ("name", "short_description", "description")),
    (Base.metadata.tables[Tag.__tablename__], ("name",)),
    (Base.metadata.tables[Category.__tablename__], ("name",)),
    (Base.metadata.tables[Collection.__tablename__], ("title",)),
):
    _table.append_constraint(
        sa.Index(
            # Revision 014 names the composite search index after its first text field.
            "ix_catalogue_products_name" if _table.name == Product.__tablename__ else None,
            search_vector(*(_table.c[name] for name in _columns)),
            postgresql_using="gin",
        )
    )


class CatalogueCacheState(TimestampMixin, Base):
    """Store the committed versions of public catalogue projections."""

    __tablename__ = "catalogue_cache_state"
    __table_args__ = (
        sa.CheckConstraint("id = 1", name="singleton_id"),
        sa.CheckConstraint("taxonomy_generation >= 1", name="taxonomy_generation_positive"),
        sa.CheckConstraint("collection_generation >= 1", name="collection_generation_positive"),
        sa.CheckConstraint("product_generation >= 1", name="product_generation_positive"),
    )

    id: Mapped[int] = mapped_column(sa.SmallInteger, primary_key=True, autoincrement=False)
    taxonomy_generation: Mapped[int] = mapped_column(sa.BigInteger, server_default="1")
    collection_generation: Mapped[int] = mapped_column(sa.BigInteger, server_default="1")
    product_generation: Mapped[int] = mapped_column(sa.BigInteger, server_default="1")
