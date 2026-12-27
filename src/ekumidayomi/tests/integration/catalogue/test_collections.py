import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import errors, repository, schemas, service
from ekumidayomi.catalogue.model import Product
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork, UnitOfWork
from ekumidayomi.tests.integration.catalogue.test_categories import admin
from ekumidayomi.tests.integration.conftest import set_search_path


async def garment(uow: UnitOfWork, actor: Actor, slug: str, category: UUID) -> Product:
    """Create a real draft garment with a primary category."""
    return await service.create_product(
        uow,
        actor,
        schemas.ProductCreate(
            name=slug,
            slug=slug,
            short_description="Linen",
            description="Summer collection",
            categories=schemas.ProductCategories(primary=category),
        ),
        correlation_id="setup",
    )


async def test_collection_lifecycle(database_connection: AsyncConnection) -> None:
    """Exercise editorial placement, independent visibility windows and lifecycle changes."""
    async with SqlAlchemyUnitOfWork(
        async_sessionmaker(database_connection, expire_on_commit=False)
    ) as uow:
        actor = await admin(uow)
        root = await service.create_category(
            uow,
            actor,
            schemas.CategoryCreate(name="Root", slug="root", position=0),
            correlation_id="setup",
        )
        dress, top, draft = [
            await garment(uow, actor, slug, root.id) for slug in ("dress", "top", "draft")
        ]
        for product in (dress, top):
            await service.create_variant(
                uow,
                actor,
                product.id,
                schemas.VariantCreate(
                    expected_version=product.version, sku=f"{product.slug}-DEFAULT"
                ),
                correlation_id="setup",
            )
            await service.publish_product(
                uow, actor, product.id, product.version, correlation_id="setup"
            )
        row = await service.create_collection(
            uow,
            actor,
            schemas.CollectionCreate(title="Summer", slug="summer"),
            correlation_id="setup",
        )
        other = await service.create_collection(
            uow, actor, schemas.CollectionCreate(title="Edit", slug="edit"), correlation_id="setup"
        )
        for collection, position in ((row, 0), (other, 1)):
            await service.place_collection(
                uow,
                actor,
                collection.id,
                schemas.HomepagePlacement(expected_version=collection.version, position=position),
                correlation_id="slot",
            )
        await service.reorder_homepage(
            uow,
            actor,
            tuple(
                schemas.FeaturedCollectionVersion(id=c.id, expected_version=c.version)
                for c in (other, row)
            ),
            correlation_id="swap",
        )
        assert (other.homepage_position, row.homepage_position) == (0, 1)
        for position, product in enumerate((dress, top, draft)):
            await service.add_collection_product(
                uow,
                actor,
                row.id,
                schemas.CollectionMembershipInput(
                    expected_version=row.version, product_id=product.id, position=position
                ),
                correlation_id="add",
            )
        members = await repository.collection_members(uow, row.id)
        await service.reorder_collection_products(
            uow,
            actor,
            row.id,
            schemas.CollectionReorder(
                expected_version=row.version, member_ids=tuple(m.id for m in reversed(members))
            ),
            correlation_id="order",
        )
        start = utc_now() - timedelta(minutes=1)
        split, end = start + timedelta(hours=1), start + timedelta(hours=2)
        await service.schedule_collection(
            uow,
            actor,
            row.id,
            schemas.CollectionSchedule(expected_version=row.version, starts_at=start, ends_at=end),
            correlation_id="schedule",
        )
        await service.schedule_collection_member(
            uow,
            actor,
            row.id,
            members[1].id,
            schemas.CollectionSchedule(expected_version=row.version, starts_at=split, ends_at=end),
            correlation_id="schedule",
        )
        assert await repository.public_collection_view(uow, row.slug, start) is None
        await service.publish_collection(uow, actor, row.id, row.version, correlation_id="publish")
        for instant, ids in ((start, (dress.id,)), (split, (top.id, dress.id))):
            view = await repository.public_collection_view(uow, row.slug, instant)
            assert view is not None and view.product_ids == ids
        assert (
            await repository.public_collection_view(uow, row.slug, start - timedelta(seconds=1))
            is None
        )
        assert await repository.public_collection_view(uow, row.slug, end) is None
        assert [c.id for c in await repository.public_collections(uow, split, homepage=True)] == [
            row.id
        ]
        assert draft.status == "draft"
        await service.archive_product(uow, actor, top.id, top.version, correlation_id="withdraw")
        view = await repository.public_collection_view(uow, row.slug, split)
        assert view is not None and view.product_ids == (dress.id,)
        await service.remove_collection_product(
            uow, actor, row.id, members[0].id, row.version, correlation_id="remove"
        )
        await service.archive_collection(uow, actor, row.id, row.version, correlation_id="archive")
        assert (
            row.homepage_position is None
            and await repository.public_collection_view(uow, row.slug, start) is None
        )


@pytest.mark.parametrize("race", ["slug", "homepage", "member"])
async def test_collection_writers(database_connection: AsyncConnection, race: str) -> None:
    """Allow one winner for a contested slug, homepage slot or versioned member position."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as uow:
        actors = (await admin(uow), await admin(uow))
        groups = [
            await service.create_collection(
                uow, actors[0], schemas.CollectionCreate(title=s, slug=s), correlation_id="setup"
            )
            for s in ("first", "second")
        ]
        root = await service.create_category(
            uow,
            actors[0],
            schemas.CategoryCreate(name="Root", slug="root", position=0),
            correlation_id="setup",
        )
        products = [await garment(uow, actors[0], s, root.id) for s in ("one", "two")]
        group_ids = [group.id for group in groups]
        product_ids = [product.id for product in products]
        schema = await uow.session.scalar(sa.text("SELECT current_schema()"))
    assert isinstance(schema, str)
    barrier = asyncio.Barrier(2)

    async def write(index: int) -> str:
        """Start a separate transaction for each admin and report its outcome."""
        async with database_connection.engine.connect() as connection:
            await set_search_path(connection, f'"{schema}", public')
            await connection.commit()
            async with SqlAlchemyUnitOfWork(
                async_sessionmaker(connection, expire_on_commit=False)
            ) as tx:
                await barrier.wait()
                try:
                    if race == "slug":
                        await service.create_collection(
                            tx,
                            actors[index],
                            schemas.CollectionCreate(title="Edit", slug="edit"),
                            correlation_id="race",
                        )
                    elif race == "homepage":
                        await service.place_collection(
                            tx,
                            actors[index],
                            group_ids[index],
                            schemas.HomepagePlacement(expected_version=1, position=0),
                            correlation_id="race",
                        )
                    else:
                        await service.add_collection_product(
                            tx,
                            actors[index],
                            group_ids[0],
                            schemas.CollectionMembershipInput(
                                expected_version=1, position=0, product_id=product_ids[index]
                            ),
                            correlation_id="race",
                        )
                except (
                    errors.CollectionSlugConflictError,
                    errors.CollectionOrderError,
                    errors.CollectionVersionConflictError,
                ) as exc:
                    return exc.code
                return "ok"

    outcomes = await asyncio.wait_for(asyncio.gather(write(0), write(1)), timeout=20)
    expected = {
        "slug": errors.CollectionSlugConflictError,
        "homepage": errors.CollectionOrderError,
        "member": errors.CollectionVersionConflictError,
    }[race]
    assert sorted(outcomes) == sorted(["ok", expected.code])
