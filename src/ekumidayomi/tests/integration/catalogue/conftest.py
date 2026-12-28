"""Shared non-media storefront fixtures for the Sprint 3 completion gate."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import repository, schemas, service
from ekumidayomi.db.dependencies import get_unit_of_work
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.helpers import override_dependencies
from ekumidayomi.tests.integration.catalogue.test_categories import admin


@dataclass(frozen=True)
class CatalogueCase:
    """Keep durable IDs and observed versions after the setup session closes."""

    actor: Actor
    product: UUID
    version: int
    root: UUID
    child: UUID
    variant: UUID
    collection: UUID
    member: UUID


@pytest.fixture
async def catalogue_http(
    api_client: AsyncClient, test_app: FastAPI, database_connection: AsyncConnection
) -> AsyncIterator[AsyncClient]:
    """Route each HTTP reader through its own UoW in the writer's test schema."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)

    async def scoped_uow() -> AsyncIterator[SqlAlchemyUnitOfWork]:
        """Close each read snapshot before the next request or mutation."""
        async with SqlAlchemyUnitOfWork(factory) as uow:
            yield uow

    with override_dependencies(test_app, {get_unit_of_work: scoped_uow}):
        yield api_client


@pytest.fixture
async def catalogue_case(database_connection: AsyncConnection) -> CatalogueCase:
    """Publish an ordered collection containing one garment with three option axes."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as uow:
        actor = await admin(uow)
        root = await service.create_category(
            uow,
            actor,
            schemas.CategoryCreate(name="Clothes", slug="clothes", position=0),
            correlation_id="setup",
        )
        child = await service.create_category(
            uow,
            actor,
            schemas.CategoryCreate(name="Coats", slug="coats", position=0, parent_id=root.id),
            correlation_id="setup",
        )
        row = await service.create_product(
            uow,
            actor,
            schemas.ProductCreate(
                name="Linen coat",
                slug="coat",
                short_description="Unlined linen",
                description="Light summer coat",
                season="Summer",
                is_new=True,
                is_limited=True,
                tags=schemas.ProductTags(labels=("Tailored",)),
                categories=schemas.ProductCategories(primary=child.id),
            ),
            correlation_id="setup",
        )
        selections = []
        for name, value in (("Colour", "Navy"), ("Size", "M"), ("Length", "Long")):
            option = await service.save_option(
                uow,
                actor,
                row.id,
                schemas.OptionWrite(expected_version=row.version, name=name),
                correlation_id="setup",
            )
            entry = await service.save_option_value(
                uow,
                actor,
                row.id,
                option.id,
                schemas.OptionValueWrite(expected_version=row.version, value=value),
                correlation_id="setup",
            )
            selections.append(schemas.OptionSelectionInput(option_id=option.id, value_id=entry.id))
        variant = await service.create_variant(
            uow,
            actor,
            row.id,
            schemas.VariantCreate(
                expected_version=row.version, sku="COAT-NAVY-M", selections=tuple(selections)
            ),
            correlation_id="setup",
        )
        await service.publish_product(uow, actor, row.id, row.version, correlation_id="setup")
        group = await service.create_collection(
            uow,
            actor,
            schemas.CollectionCreate(title="Summer edit", slug="summer-edit"),
            correlation_id="setup",
        )
        await service.add_collection_product(
            uow,
            actor,
            group.id,
            schemas.CollectionMembershipInput(
                expected_version=group.version, product_id=row.id, position=0
            ),
            correlation_id="setup",
        )
        await service.publish_collection(
            uow, actor, group.id, group.version, correlation_id="setup"
        )
        (member,) = await repository.collection_members(uow, group.id)
        return CatalogueCase(
            actor, row.id, row.version, root.id, child.id, variant.id, group.id, member.id
        )
