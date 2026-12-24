"""Explicit adjacency-list queries. Writers serialize structural checks in PostgreSQL."""

from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import CTE

from ekumidayomi.catalogue.model import Category
from ekumidayomi.db.uow import UnitOfWork

CATEGORY_TREE_LOCK = 3_001_001


async def lock_category_tree(uow: UnitOfWork) -> None:
    """Acquire the shared tree-writer advisory lock until this transaction ends."""
    await uow.session.execute(sa.select(sa.func.pg_advisory_xact_lock(CATEGORY_TREE_LOCK)))


async def find_category(
    uow: UnitOfWork, category_id: UUID, *, lock: bool = False
) -> Category | None:
    """Refresh a category by ID, optionally locking the row for an update."""
    return await uow.session.get(
        Category, category_id, with_for_update=lock, populate_existing=True
    )


async def find_category_by_slug(uow: UnitOfWork, slug: str) -> Category | None:
    """Look up a category by its exact normalized slug, regardless of visibility."""
    return (
        await uow.session.scalars(sa.select(Category).where(Category.slug == slug))
    ).one_or_none()


async def list_category_children(uow: UnitOfWork, parent_id: UUID | None) -> tuple[Category, ...]:
    """Return direct children in sibling order, or ordered roots when parent_id is None."""
    stmt = (
        sa.select(Category)
        .where(Category.parent_id == parent_id)
        .order_by(Category.position, Category.id)
    )
    return tuple((await uow.session.scalars(stmt.execution_options(populate_existing=True))).all())


def _walk(seed: ColumnElement[bool], *, upwards: bool = False, public_only: bool = False) -> CTE:
    """Build a recursive query from the seed, filtering each level for public walks."""
    cols = (Category.id, Category.parent_id)
    start = sa.select(*cols, sa.literal(1).label("depth")).where(seed)
    visible = sa.and_(Category.is_active.is_(True), Category.is_navigation_visible.is_(True))
    if public_only:
        start = start.where(visible)
    walk = start.cte("category_walk", recursive=True)
    link = Category.id == walk.c.parent_id if upwards else Category.parent_id == walk.c.id
    step = sa.select(*cols, walk.c.depth + 1).join(walk, link)
    if public_only:
        step = step.where(visible)
    return walk.union_all(step)


async def category_ancestors(uow: UnitOfWork, category_id: UUID) -> tuple[Category, ...]:
    """Strict ancestors, from the direct parent up to the root."""
    walk = _walk(Category.id == category_id, upwards=True)
    stmt = (
        sa.select(Category)
        .join(walk, Category.id == walk.c.id)
        .where(walk.c.depth > 1)
        .order_by(walk.c.depth)
    )
    return tuple((await uow.session.scalars(stmt)).all())


async def category_subtree_ids(uow: UnitOfWork, category_id: UUID) -> tuple[UUID, ...]:
    """Return the category and its descendants by increasing depth, then UUID."""
    walk = _walk(Category.id == category_id)
    return tuple(
        (await uow.session.scalars(sa.select(walk.c.id).order_by(walk.c.depth, walk.c.id))).all()
    )


async def subtree_height(uow: UnitOfWork, category_id: UUID) -> int:
    """Count levels on the longest path, returning one for a leaf or zero for a missing ID."""
    walk = _walk(Category.id == category_id)
    return int(await uow.session.scalar(sa.select(sa.func.max(walk.c.depth))) or 0)


async def category_tree(uow: UnitOfWork, *, public_only: bool) -> tuple[Category, ...]:
    """Load ordered rows from the roots, pruning hidden and inactive branches for public reads."""
    walk = _walk(Category.parent_id.is_(None), public_only=public_only)
    stmt = (
        sa.select(Category)
        .join(walk, Category.id == walk.c.id)
        .order_by(walk.c.depth, Category.parent_id, Category.position, Category.id)
        .execution_options(populate_existing=True)
    )
    return tuple((await uow.session.scalars(stmt)).all())
