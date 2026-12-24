from __future__ import annotations

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, mapped_column

from ekumidayomi.db.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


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
