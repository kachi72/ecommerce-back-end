"""Behaviour and writer races in a disposable PostgreSQL schema."""

import asyncio
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.audit.model import AuditRecord
from ekumidayomi.auth.model import AuthSession
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import repository, service
from ekumidayomi.catalogue.errors import CategoryHierarchyError, CategorySlugConflictError
from ekumidayomi.catalogue.model import Category
from ekumidayomi.catalogue.schemas import (
    CategoryCreate,
    CategoryMove,
    CategoryReorder,
    SiblingVersion,
    category_views,
)
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork, UnitOfWork
from ekumidayomi.tests.integration.conftest import set_search_path
from ekumidayomi.users.model import Role, User


async def admin(uow: UnitOfWork) -> Actor:
    """Persist a verified admin and a live session for exercising authorized mutations."""
    now = utc_now()
    user = User(
        id=uuid4(), email=f"{uuid4()}@example.com", role=Role.ADMIN.value, email_verified_at=now
    )
    uow.session.add(user)
    await uow.session.flush()
    session = AuthSession(
        id=uuid4(),
        user_id=user.id,
        secret_hash=uuid4().hex,
        created_at=now,
        authenticated_at=now,
        expires_at=now + timedelta(hours=1),
    )
    uow.session.add(session)
    await uow.commit()
    return Actor(user.id, session.id, Role.ADMIN, now)


async def test_hierarchy_journey(database_connection: AsyncConnection) -> None:
    """Exercise ordering, subtree moves, public visibility and parent deletion in PostgreSQL."""
    async with SqlAlchemyUnitOfWork(
        async_sessionmaker(database_connection, expire_on_commit=False)
    ) as uow:
        actor = await admin(uow)

        async def create(slug: str, position: int, parent: UUID | None = None) -> Category:
            """Create a category through the service with the test admin's unit of work."""
            return await service.create_category(
                uow,
                actor,
                CategoryCreate(name=slug, slug=slug, position=position, parent_id=parent),
                correlation_id="journey",
            )

        clothing = await create("clothing", 0)
        other = await create("other", 1)
        dresses = await create("dresses", 0, clothing.id)
        mini = await create("mini", 0, dresses.id)
        assert await repository.find_category_by_slug(uow, "mini") is mini
        assert await repository.category_ancestors(uow, mini.id) == (dresses, clothing)
        assert await repository.category_subtree_ids(uow, clothing.id) == (
            clothing.id,
            dresses.id,
            mini.id,
        )
        await service.reorder_categories(
            uow,
            actor,
            CategoryReorder(
                parent_id=None,
                siblings=tuple(
                    SiblingVersion(id=r.id, expected_version=r.version) for r in (other, clothing)
                ),
            ),
            correlation_id="reorder",
        )
        assert await repository.list_category_children(uow, None) == (other, clothing)
        await service.move_category(
            uow,
            actor,
            dresses.id,
            CategoryMove(expected_version=1, parent_id=other.id, position=0),
            correlation_id="move",
        )
        assert await repository.category_ancestors(uow, mini.id) == (dresses, other)
        for active in (False, True):
            await service.set_category_active(
                uow,
                actor,
                other.id,
                is_active=active,
                expected_version=other.version,
                correlation_id="visibility",
            )
            views = category_views(await repository.category_tree(uow, public_only=True))
            if active:
                assert views[0].children[0].children[0].id == mini.id
            else:
                assert [v.id for v in views] == [clothing.id]
        assert len(await repository.category_tree(uow, public_only=False)) == 4
        actions = (await uow.session.scalars(sa.select(AuditRecord.action))).all()
        assert actions.count("catalogue.category_reordered") == 2
        assert "catalogue.category_deactivated" in actions
        with pytest.raises(IntegrityError):
            await uow.session.execute(sa.delete(Category).where(Category.id == other.id))
        await uow.rollback()


@pytest.mark.parametrize(
    "same_slug", [True, False], ids=["duplicate-slug", "duplicate-root-position"]
)
async def test_independent_category_writers(
    database_connection: AsyncConnection, same_slug: bool
) -> None:
    """Verify competing writes on separate connections leave one category and one audit record."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as setup:
        actors = (await admin(setup), await admin(setup))
        schema = await setup.session.scalar(sa.text("SELECT current_schema()"))
    assert isinstance(schema, str)
    barrier = asyncio.Barrier(2)

    async def write(index: int) -> str:
        """Race one category creation in the test schema and return its outcome."""
        async with database_connection.engine.connect() as connection:
            await set_search_path(connection, f'"{schema}", public')
            await connection.commit()
            async with SqlAlchemyUnitOfWork(
                async_sessionmaker(connection, expire_on_commit=False)
            ) as uow:
                await barrier.wait()
                data = CategoryCreate(
                    name="Race",
                    slug="race" if same_slug else f"race-{index}",
                    position=index if same_slug else 0,
                )
                try:
                    await service.create_category(uow, actors[index], data, correlation_id="race")
                except (CategorySlugConflictError, CategoryHierarchyError) as error:
                    return error.code
                return "created"

    results = await asyncio.wait_for(asyncio.gather(write(0), write(1)), timeout=20)
    conflict = CategorySlugConflictError if same_slug else CategoryHierarchyError
    assert sorted(results) == sorted(["created", conflict.code])
    async with SqlAlchemyUnitOfWork(factory) as verify:
        assert await verify.session.scalar(sa.select(sa.func.count()).select_from(Category)) == 1
        assert await verify.session.scalar(sa.select(sa.func.count()).select_from(AuditRecord)) == 1
