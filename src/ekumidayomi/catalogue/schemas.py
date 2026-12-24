"""Validated category commands and navigation views."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from typing import Annotated, Self
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StrictBool, model_validator

from ekumidayomi.catalogue.model import Category
from ekumidayomi.catalogue.normalization import normalize_label, normalize_slug

MAX_CATEGORY_DEPTH = 5
type Position = Annotated[int, Field(strict=True, ge=0, le=2147483647)]
type Version = Annotated[int, Field(strict=True, ge=1)]
type Slug = Annotated[str, AfterValidator(normalize_slug)]
type Name = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=120))]
type Description = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=1000))]


class Command(BaseModel):
    """Base schema for immutable category inputs with a fixed set of fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class CategoryCreate(Command):
    """Describe a new category and its initial placement and visibility."""

    slug: Slug
    name: Name
    description: Description | None = None
    parent_id: UUID | None = None
    position: Position
    is_active: StrictBool = True
    is_navigation_visible: StrictBool = True


class CategoryUpdate(Command):
    """Specify the category fields to edit and the version on which the edit is based."""

    expected_version: Version
    slug: Slug | None = None
    name: Name | None = None
    description: Description | None = None
    is_navigation_visible: StrictBool | None = None

    @model_validator(mode="after")
    def check_edits(self) -> Self:
        """Require at least one explicit edit and allow only the description to be cleared."""
        edits = self.model_fields_set - {"expected_version"}
        if not edits or any(getattr(self, key) is None for key in edits - {"description"}):
            raise ValueError("supply category edits; only description may be cleared")
        return self


class CategoryMove(Command):
    """Specify the destination parent and sibling position for a versioned move."""

    expected_version: Version
    parent_id: UUID | None
    position: Position


class SiblingVersion(Command):
    """Identify one sibling and the version the caller observed."""

    id: UUID
    expected_version: Version


class CategoryReorder(Command):
    """Supply the full sequence of versioned siblings in their requested order."""

    parent_id: UUID | None
    siblings: tuple[SiblingVersion, ...] = Field(min_length=1)


class CategoryView(CategoryCreate):
    """Represent a category and its ordered children in a navigation tree."""

    id: UUID
    version: Version
    children: tuple[CategoryView, ...] = ()

    @model_validator(mode="after")
    def check_depth(self) -> Self:
        """Reject a view whose deepest descendant exceeds the five-level limit."""
        level = self.children
        for _ in range(MAX_CATEGORY_DEPTH - 1):
            level = tuple(child for node in level for child in node.children)
        if level:
            raise ValueError("category tree exceeds five levels")
        return self


def category_views(rows: Sequence[Category]) -> tuple[CategoryView, ...]:
    """Nest rows by parent ID, preserving their input order within each sibling group."""
    siblings: dict[UUID | None, list[Category]] = defaultdict(list)
    for row in rows:
        siblings[row.parent_id].append(row)

    def build(row: Category) -> CategoryView:
        """Build one navigation node recursively from its grouped children."""
        return CategoryView(
            id=row.id,
            parent_id=row.parent_id,
            name=row.name,
            slug=row.slug,
            description=row.description,
            position=row.position,
            version=row.version,
            is_active=row.is_active,
            is_navigation_visible=row.is_navigation_visible,
            children=tuple(build(child) for child in siblings[row.id]),
        )

    return tuple(build(root) for root in siblings[None])
