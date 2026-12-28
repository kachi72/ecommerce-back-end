import asyncio
from datetime import timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.audit.model import AuditRecord
from ekumidayomi.catalogue import errors, repository, schemas, service
from ekumidayomi.catalogue.model import ProductCategory
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.test_categories import admin
from ekumidayomi.tests.integration.conftest import set_search_path


async def test_product_lifecycle(database_connection: AsyncConnection) -> None:
    """Exercise publication boundaries, category and tag replacement, aliases and archival."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as uow:
        actor = await admin(uow)
        cid = str(uuid4())
        root = await service.create_category(
            uow,
            actor,
            schemas.CategoryCreate(name="Clothing", slug="clothing", position=0),
            correlation_id=cid,
        )
        child = await service.create_category(
            uow,
            actor,
            schemas.CategoryCreate(name="Dresses", slug="dresses", position=0, parent_id=root.id),
            correlation_id=cid,
        )
        row = await service.create_product(
            uow,
            actor,
            schemas.ProductCreate(
                name="Day dress",
                short_description="Linen",
                description="Full length",
                slug="day",
                categories=schemas.ProductCategories(primary=root.id),
            ),
            correlation_id=cid,
        )
        key = row.id
        start = utc_now()
        assert await repository.resolve_product_slug(uow, "day", public_at=start) is None
        await service.categorize_product(
            uow,
            actor,
            key,
            row.version,
            schemas.ProductCategories(primary=child.id, secondary=(root.id,)),
            correlation_id=cid,
        )
        await service.tag_product(
            uow, actor, key, row.version, schemas.ProductTags(labels=("Linen",)), correlation_id=cid
        )
        await service.change_product_slug(
            uow, actor, key, row.version, "day-dress", correlation_id=cid
        )
        end = start + timedelta(days=1)
        await service.schedule_product(
            uow,
            actor,
            key,
            schemas.ProductSchedule(expected_version=row.version, starts=start, ends=end),
            correlation_id=cid,
        )
        await service.create_variant(
            uow,
            actor,
            key,
            schemas.VariantCreate(expected_version=row.version, sku="DAY-DEFAULT"),
            correlation_id=cid,
        )
        await service.publish_product(uow, actor, key, row.version, correlation_id=cid)
        assert await repository.resolve_product_slug(uow, "day", public_at=start) == (row, True)
        assert await repository.resolve_product_slug(uow, "day-dress", public_at=start) == (
            row,
            False,
        )
        assert await repository.resolve_product_slug(uow, "day", public_at=end) is None
        await service.set_category_active(
            uow, actor, root.id, is_active=False, expected_version=root.version, correlation_id=cid
        )
        assert await repository.resolve_product_slug(uow, "day", public_at=start) is None
        await service.archive_product(uow, actor, key, row.version, correlation_id=cid)
        assert row.publish_starts_at is row.publish_ends_at is None
        assert await repository.resolve_product_slug(uow, "day") == (row, True)
        view = await repository.product_admin_view(uow, row)
        assert view.categories is not None
        assert view.tags.labels == ("Linen",) and view.categories.ordered() == (child.id, root.id)
        actions = set(await uow.session.scalars(sa.select(AuditRecord.action)))
        assert {
            "catalogue.product_categorized",
            "catalogue.product_tagged",
            "catalogue.product_scheduled",
            "catalogue.product_created",
        } <= actions
        with pytest.raises(IntegrityError):
            await uow.session.execute(
                sa.update(ProductCategory)
                .where(ProductCategory.product_id == key)
                .values(is_primary=True)
            )
        await uow.rollback()


@pytest.mark.parametrize("race", ["reserve", "historical", "publish"])
async def test_concurrent_writers(database_connection: AsyncConnection, race: str) -> None:
    """Exercise canonical reservations, alias continuity and stale publication edits."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as setup:
        actors = (await admin(setup), await admin(setup))
        root = await service.create_category(
            setup,
            actors[0],
            schemas.CategoryCreate(name="Root", slug="root", position=0),
            correlation_id="setup",
        )
        data = schemas.ProductCreate(
            name="Dress",
            short_description="Linen",
            description="Summer",
            slug="original",
            categories=schemas.ProductCategories(primary=root.id),
        )
        row = await service.create_product(setup, actors[0], data, correlation_id="setup")
        if race == "publish":
            await service.create_variant(
                setup,
                actors[0],
                row.id,
                schemas.VariantCreate(expected_version=row.version, sku="RACE-DEFAULT"),
                correlation_id="setup",
            )
        key, version = row.id, row.version
        schema = await setup.session.scalar(sa.text("SELECT current_schema()"))
    assert isinstance(schema, str)
    barrier = asyncio.Barrier(2)

    async def write(index: int) -> str:
        """Start both transactions together and return the observed domain outcome."""
        async with database_connection.engine.connect() as connection:
            await set_search_path(connection, f'"{schema}", public')
            await connection.commit()
            async with SqlAlchemyUnitOfWork(
                async_sessionmaker(connection, expire_on_commit=False)
            ) as uow:
                await barrier.wait()
                try:
                    if race == "publish":
                        await service.publish_product(
                            uow, actors[index], key, version, correlation_id="race"
                        )
                    elif index == 0:
                        await service.change_product_slug(
                            uow, actors[0], key, version, "next", correlation_id="race"
                        )
                    else:
                        slug = "original" if race == "historical" else "next"
                        await service.create_product(
                            uow,
                            actors[1],
                            data.model_copy(update={"slug": slug}),
                            correlation_id="race",
                        )
                except (
                    errors.ProductSlugConflictError,
                    errors.ProductVersionConflictError,
                ) as error:
                    return error.code
                return "ok"

    outcomes = await asyncio.wait_for(asyncio.gather(write(0), write(1)), timeout=20)
    conflict = (
        errors.ProductVersionConflictError if race == "publish" else errors.ProductSlugConflictError
    )
    assert sorted(outcomes) == sorted(["ok", conflict.code])
    async with SqlAlchemyUnitOfWork(factory) as verify:
        assert (
            await verify.session.scalar(
                sa.select(sa.func.count())
                .select_from(AuditRecord)
                .where(AuditRecord.correlation_id == "race")
            )
            == 1
        )
        if race == "historical":
            resolved = await repository.resolve_product_slug(verify, "original")
            assert resolved is not None and resolved[0].id == key and resolved[1]
