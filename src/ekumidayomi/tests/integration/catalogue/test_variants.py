import asyncio

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.catalogue import errors, repository, schemas, service
from ekumidayomi.catalogue.model import ProductVariant, VariantOptionValue
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.test_categories import admin
from ekumidayomi.tests.integration.catalogue.test_collections import garment
from ekumidayomi.tests.integration.conftest import set_search_path


async def test_variant_lifecycle(database_connection: AsyncConnection) -> None:
    """Generate, reorder, publish and protect a product's last active configuration."""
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
        row = await garment(uow, actor, "dress", root.id)
        colour = await service.save_option(
            uow,
            actor,
            row.id,
            schemas.OptionWrite(expected_version=row.version, name="Colour"),
            correlation_id="edit",
        )
        size = await service.save_option(
            uow,
            actor,
            row.id,
            schemas.OptionWrite(expected_version=row.version, name="Size"),
            correlation_id="edit",
        )
        red = await service.save_option_value(
            uow,
            actor,
            row.id,
            colour.id,
            schemas.OptionValueWrite(
                expected_version=row.version, value="Red", swatch_hex="#cc0000"
            ),
            correlation_id="edit",
        )
        for label in ("S", "M"):
            await service.save_option_value(
                uow,
                actor,
                row.id,
                size.id,
                schemas.OptionValueWrite(expected_version=row.version, value=label),
                correlation_id="edit",
            )
        await service.reorder_options(
            uow,
            actor,
            row.id,
            schemas.CatalogueOrder(expected_version=row.version, ids=(size.id, colour.id)),
            correlation_id="edit",
        )
        rows = await service.generate_variant_matrix(
            uow,
            actor,
            row.id,
            schemas.VariantMatrixInput(expected_version=row.version, sku_prefix="DR"),
            correlation_id="matrix",
        )
        assert len(rows) == 2
        assert not await service.generate_variant_matrix(
            uow,
            actor,
            row.id,
            schemas.VariantMatrixInput(expected_version=row.version, sku_prefix="DR"),
            correlation_id="repeat",
        )
        await service.reorder_variants(
            uow,
            actor,
            row.id,
            schemas.CatalogueOrder(expected_version=row.version, ids=(rows[1].id, rows[0].id)),
            correlation_id="sort",
        )
        assert [o.name for o in await repository.option_views(uow, row.id)] == ["Size", "Colour"]
        assert not await repository.public_variant_views(uow, row.id, utc_now())
        await service.publish_product(uow, actor, row.id, row.version, correlation_id="publish")
        view = await repository.public_variant_views(uow, row.id, utc_now())
        assert [v.id for v in view] == [rows[1].id, rows[0].id]
        assert view[0].selections[-1].value_id == red.id
        await service.set_variant_active(
            uow,
            actor,
            row.id,
            rows[0].id,
            schemas.VariantActivation(
                expected_version=row.version, variant_version=rows[0].version, is_active=False
            ),
            correlation_id="retire",
        )
        with pytest.raises(errors.PublishedVariantRequiredError):
            await service.set_variant_active(
                uow,
                actor,
                row.id,
                rows[1].id,
                schemas.VariantActivation(
                    expected_version=row.version, variant_version=rows[1].version, is_active=False
                ),
                correlation_id="retire",
            )


async def test_foreign_value_is_rejected_by_postgres(database_connection: AsyncConnection) -> None:
    """A value from another product cannot satisfy the selection's composite FK."""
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
        first = await garment(uow, actor, "one", root.id)
        second = await garment(uow, actor, "two", root.id)
        option = await service.save_option(
            uow,
            actor,
            first.id,
            schemas.OptionWrite(expected_version=first.version, name="Size"),
            correlation_id="edit",
        )
        value = await service.save_option_value(
            uow,
            actor,
            first.id,
            option.id,
            schemas.OptionValueWrite(expected_version=first.version, value="M"),
            correlation_id="edit",
        )
        variant = await service.create_variant(
            uow,
            actor,
            second.id,
            schemas.VariantCreate(expected_version=second.version, sku="DEFAULT"),
            correlation_id="edit",
        )
        uow.session.add(
            VariantOptionValue(
                product_id=second.id, variant_id=variant.id, option_id=option.id, value_id=value.id
            )
        )
        with pytest.raises(IntegrityError):
            await uow.session.flush()
        await uow.rollback()


@pytest.mark.parametrize("same_sku", [True, False], ids=["sku", "combination"])
async def test_variant_writer_race(database_connection: AsyncConnection, same_sku: bool) -> None:
    """Enforce global SKU and per-product combination uniqueness across sessions."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as setup:
        actor = await admin(setup)
        root = await service.create_category(
            setup,
            actor,
            schemas.CategoryCreate(name="Root", slug="root", position=0),
            correlation_id="setup",
        )
        one = await garment(setup, actor, "one", root.id)
        two = await garment(setup, actor, "two", root.id)
        owners = (one.id, two.id if same_sku else one.id)
        schema = await setup.session.scalar(sa.text("SELECT current_schema()"))
    assert isinstance(schema, str)
    barrier = asyncio.Barrier(2)

    async def insert(index: int) -> str:
        """Attempt a real insert and return the losing constraint name."""
        async with database_connection.engine.connect() as conn:
            await set_search_path(conn, f'"{schema}", public')
            await conn.commit()
            async with SqlAlchemyUnitOfWork(async_sessionmaker(conn, expire_on_commit=False)) as tx:
                tx.session.add(
                    ProductVariant(
                        product_id=owners[index],
                        sku="DD" if same_sku else f"DD-{index}",
                        combination_key="default",
                        position=index,
                    )
                )
                await barrier.wait()
                try:
                    await tx.commit()
                except IntegrityError as exc:
                    cause = exc.orig.__cause__ if exc.orig is not None else None
                    return str(getattr(cause, "constraint_name", None))
                return "created"

    expected = (
        "uq_catalogue_product_variants_sku"
        if same_sku
        else "uq_catalogue_product_variants_product_id_combination_key"
    )
    assert sorted(
        await asyncio.wait_for(asyncio.gather(insert(0), insert(1)), timeout=20)
    ) == sorted(["created", expected])
