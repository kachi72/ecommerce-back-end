from unittest.mock import AsyncMock, Mock

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.cache.client import CacheClient
from ekumidayomi.catalogue import cache, repository, schemas, service
from ekumidayomi.catalogue.errors import ProductNotFoundError
from ekumidayomi.catalogue.read_service import CatalogueReader
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.test_categories import admin
from ekumidayomi.tests.integration.catalogue.test_collections import garment


async def test_generation_commit_and_rollback(
    database_connection: AsyncConnection, fake_redis: Redis
) -> None:
    """Publish a new generation only on commit; skip obsolete data even if cleanup fails."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    client = CacheClient[object](fake_redis)
    offline = Mock(spec=Redis)
    offline.delete = AsyncMock(side_effect=RedisConnectionError())
    cleanup = cache.CatalogueCleanup(CacheClient[object](offline), "test")
    async with SqlAlchemyUnitOfWork(factory) as uow:
        actor = await admin(uow)
    async with SqlAlchemyUnitOfWork(factory) as uow:
        reader = await CatalogueReader.open(uow, client, "test")
        assert await reader.categories() == ()
        original = reader.generation
        key = cache.catalogue_key(
            "test", "category-tree", {}, original.token("category-tree", None)
        )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        uow.session.info["catalogue_cleanup"] = cleanup
        await cache.bump(uow, "taxonomy")
        await uow.rollback()
        assert (await cache.visibility_state(uow, utc_now()))[0] == original
        offline.delete.assert_not_awaited()
        await service.create_category(
            uow,
            actor,
            schemas.CategoryCreate(name="Coats", slug="coats", position=0),
            correlation_id="cache-test",
        )
    offline.delete.assert_awaited_once_with(key.render())
    assert await client.get(key) == []
    async with SqlAlchemyUnitOfWork(factory) as uow:
        reader = await CatalogueReader.open(uow, client, "test")
        assert reader.generation == cache.CatalogueGeneration(2, 1, 2)
        assert [category.slug for category in await reader.categories()] == ["coats"]
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await service.create_collection(
            uow,
            actor,
            schemas.CollectionCreate(title="Winter", slug="winter"),
            correlation_id="cache-test",
        )
        assert (await cache.visibility_state(uow, utc_now()))[0] == cache.CatalogueGeneration(
            2, 2, 2
        )
        await cache.bump(uow, "products")
        await uow.commit()
        assert (await cache.visibility_state(uow, utc_now()))[0] == cache.CatalogueGeneration(
            2, 2, 3
        )


async def test_warm_membership_variant_and_unpublication(
    database_connection: AsyncConnection,
    fake_redis: Redis,
) -> None:
    """Refresh a hot collection and both product slugs after edits without waiting for TTL."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    client = CacheClient[object](fake_redis)
    async with SqlAlchemyUnitOfWork(factory) as uow:
        actor = await admin(uow)
        category = await service.create_category(
            uow,
            actor,
            schemas.CategoryCreate(name="Summer", slug="summer", position=0),
            correlation_id="setup",
        )
        product = await garment(uow, actor, "linen", category.id)
        option = await service.save_option(
            uow,
            actor,
            product.id,
            schemas.OptionWrite(expected_version=product.version, name="Size"),
            correlation_id="setup",
        )
        for size in ("M", "L"):
            value = await service.save_option_value(
                uow,
                actor,
                product.id,
                option.id,
                schemas.OptionValueWrite(expected_version=product.version, value=size),
                correlation_id="setup",
            )
            variant = await service.create_variant(
                uow,
                actor,
                product.id,
                schemas.VariantCreate(
                    expected_version=product.version,
                    sku=f"LINEN-{size}",
                    selections=(
                        schemas.OptionSelectionInput(option_id=option.id, value_id=value.id),
                    ),
                ),
                correlation_id="setup",
            )
        await service.publish_product(
            uow, actor, product.id, product.version, correlation_id="setup"
        )
        collection = await service.create_collection(
            uow, actor, schemas.CollectionCreate(title="Edit", slug="edit"), correlation_id="setup"
        )
        await service.add_collection_product(
            uow,
            actor,
            collection.id,
            schemas.CollectionMembershipInput(
                expected_version=collection.version, product_id=product.id, position=0
            ),
            correlation_id="setup",
        )
        (member,) = await repository.collection_members(uow, collection.id)
        await service.publish_collection(
            uow, actor, collection.id, collection.version, correlation_id="setup"
        )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        reader = await CatalogueReader.open(uow, client, "test")
        assert (await reader.collection("edit")).product_ids == (product.id,)
        before = await reader.product("linen")
        assert isinstance(before, schemas.ProductDetail) and len(before.variants) == 2
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await service.set_variant_active(
            uow,
            actor,
            product.id,
            variant.id,
            schemas.VariantActivation(
                expected_version=product.version, variant_version=variant.version, is_active=False
            ),
            correlation_id="disable",
        )
        await service.change_product_slug(
            uow, actor, product.id, product.version + 1, "new-linen", correlation_id="rename"
        )
        await service.remove_collection_product(
            uow, actor, collection.id, member.id, collection.version, correlation_id="remove"
        )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        reader = await CatalogueReader.open(uow, client, "test")
        assert await reader.product("linen") == schemas.CanonicalProduct(slug="new-linen")
        current = await reader.product("new-linen")
        assert isinstance(current, schemas.ProductDetail) and len(current.variants) == 1
        assert (await reader.collection("edit")).product_ids == ()
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await service.unpublish_product(
            uow, actor, product.id, product.version + 2, correlation_id="withdraw"
        )
    async with SqlAlchemyUnitOfWork(factory) as uow:
        reader = await CatalogueReader.open(uow, client, "test")
        for slug in ("linen", "new-linen"):
            with pytest.raises(ProductNotFoundError):
                await reader.product(slug)
