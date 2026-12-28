"""Race conflicting catalogue commands on separate PostgreSQL connections."""

import asyncio
from collections.abc import Awaitable, Callable

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.audit.model import AuditRecord
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import errors, repository, schemas, service
from ekumidayomi.catalogue.model import ProductVariant
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.conftest import CatalogueCase
from ekumidayomi.tests.integration.catalogue.test_categories import admin
from ekumidayomi.tests.integration.conftest import set_search_path


async def race(
    connection: AsyncConnection,
    schema: str,
    command: Callable[[SqlAlchemyUnitOfWork, int], Awaitable[None]],
) -> list[str]:
    """Release two independent transactions together and capture only expected conflicts."""
    gate = asyncio.Barrier(2)

    async def run(index: int) -> str:
        """Bind the writer to the fixture schema before entering the barrier."""
        async with connection.engine.connect() as writer:
            await set_search_path(writer, f'"{schema}", public')
            await writer.commit()
            async with SqlAlchemyUnitOfWork(
                async_sessionmaker(writer, expire_on_commit=False)
            ) as tx:
                await gate.wait()
                try:
                    await command(tx, index)
                except (
                    errors.CategoryVersionConflictError,
                    errors.CategoryHierarchyError,
                    errors.ProductVersionConflictError,
                ) as exc:
                    return exc.code
                return "ok"

    results = await asyncio.wait_for(asyncio.gather(run(0), run(1)), timeout=20)
    return list(results)


async def test_publish_vs_disable_last_variant(
    catalogue_case: CatalogueCase,
    database_connection: AsyncConnection,
) -> None:
    """Only the winning command changes readiness, aggregate version and audit history."""
    case = catalogue_case
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as setup:
        actors = (case.actor, await admin(setup))
        row = await service.unpublish_product(
            setup, case.actor, case.product, case.version, correlation_id="setup"
        )
        version = row.version
        variant = await setup.session.get(ProductVariant, case.variant)
        assert variant is not None
        variant_version = variant.version
        schema = await setup.session.scalar(sa.text("SELECT current_schema()"))
    assert isinstance(schema, str)

    async def compete(uow: SqlAlchemyUnitOfWork, index: int) -> None:
        """Use the same observed product version for both commands."""
        if index == 0:
            await service.publish_product(
                uow, actors[index], case.product, version, correlation_id="race"
            )
        else:
            await service.set_variant_active(
                uow,
                actors[index],
                case.product,
                case.variant,
                schemas.VariantActivation(
                    expected_version=version, variant_version=variant_version, is_active=False
                ),
                correlation_id="race",
            )

    results = await race(database_connection, schema, compete)
    assert sorted(results) == sorted(["ok", errors.ProductVersionConflictError.code])
    async with SqlAlchemyUnitOfWork(factory) as check:
        product = await repository.find_product(check, case.product)
        remaining = await check.session.get(ProductVariant, case.variant)
        assert product is not None and product.version == version + 1
        assert remaining is not None and remaining.is_active == (results[0] == "ok")
        assert product.status == ("published" if results[0] == "ok" else "draft")
        actions = (
            await check.session.scalars(
                sa.select(AuditRecord.action).where(AuditRecord.correlation_id == "race")
            )
        ).all()
        assert actions == [
            "catalogue.product_published" if results[0] == "ok" else "catalogue.variant_deactivated"
        ]


async def test_reorder_vs_subtree_move(database_connection: AsyncConnection) -> None:
    """A stale reorder or move cannot overwrite the winning sibling layout."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as setup:
        actors: tuple[Actor, Actor] = (await admin(setup), await admin(setup))
        roots = [
            await service.create_category(
                setup,
                actors[0],
                schemas.CategoryCreate(name=slug, slug=slug, position=pos),
                correlation_id="setup",
            )
            for pos, slug in enumerate(("left", "right"))
        ]
        left, right = (r.id for r in roots)
        child = await service.create_category(
            setup,
            actors[0],
            schemas.CategoryCreate(name="Leaf", slug="leaf", position=0, parent_id=left),
            correlation_id="setup",
        )
        leaf = child.id
        siblings = tuple(
            schemas.SiblingVersion(id=r.id, expected_version=r.version) for r in reversed(roots)
        )
        move = schemas.CategoryMove(parent_id=right, position=0, expected_version=roots[0].version)
        schema = await setup.session.scalar(sa.text("SELECT current_schema()"))
    assert isinstance(schema, str)

    async def compete(uow: SqlAlchemyUnitOfWork, index: int) -> None:
        """Move the left subtree or reverse the original root set."""
        if index == 0:
            await service.move_category(uow, actors[0], left, move, correlation_id="move")
        else:
            await service.reorder_categories(
                uow,
                actors[1],
                schemas.CategoryReorder(parent_id=None, siblings=siblings),
                correlation_id="reorder",
            )

    moved, reordered = await race(database_connection, schema, compete)
    if moved == "ok":
        assert reordered == errors.CategoryHierarchyError.code
    else:
        assert moved == errors.CategoryVersionConflictError.code and reordered == "ok"
    async with SqlAlchemyUnitOfWork(factory) as check:
        roots_after = await repository.list_category_children(check, None)
        assert [r.id for r in roots_after] == ([right] if moved == "ok" else [right, left])
        ancestors = await repository.category_ancestors(check, leaf)
        assert [r.id for r in ancestors] == ([left, right] if moved == "ok" else [left])
        losing = "reorder" if moved == "ok" else "move"
        assert not await check.session.scalar(
            sa.select(sa.exists().where(AuditRecord.correlation_id == losing))
        )
