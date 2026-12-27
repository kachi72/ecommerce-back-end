from datetime import timedelta

import pytest
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.cache.client import CacheClient
from ekumidayomi.catalogue import read_service, schemas, service
from ekumidayomi.catalogue.errors import ProductNotFoundError
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.test_categories import admin
from ekumidayomi.tests.integration.catalogue.test_collections import garment


async def test_public_journey(
    database_connection: AsyncConnection, fake_redis: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check category ancestry, schedule cutoffs, filtering, alias privacy and warm-cache edits."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    cache = CacheClient[object](fake_redis)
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
            schemas.CategoryCreate(name="Outerwear", slug="outer", position=0, parent_id=root.id),
            correlation_id="setup",
        )
        row = await garment(uow, actor, "coat", child.id)
        draft = await garment(uow, actor, "draft", child.id)
        options = {}
        for name, values in (("Colour", ("Navy", "Red")), ("Size", ("S", "M"))):
            opt = await service.save_option(
                uow,
                actor,
                row.id,
                schemas.OptionWrite(expected_version=row.version, name=name),
                correlation_id="setup",
            )
            for value in values:
                saved = await service.save_option_value(
                    uow,
                    actor,
                    row.id,
                    opt.id,
                    schemas.OptionValueWrite(expected_version=row.version, value=value),
                    correlation_id="setup",
                )
                options[value] = schemas.OptionSelectionInput(option_id=opt.id, value_id=saved.id)
        for colour, size in (("Navy", "S"), ("Red", "M")):
            await service.create_variant(
                uow,
                actor,
                row.id,
                schemas.VariantCreate(
                    expected_version=row.version,
                    sku=f"COAT-{size}",
                    selections=(options[colour], options[size]),
                ),
                correlation_id="setup",
            )
        await service.change_product_slug(
            uow, actor, row.id, row.version, "winter-coat", correlation_id="setup"
        )
        await service.publish_product(uow, actor, row.id, row.version, correlation_id="setup")
        edit = await service.create_collection(
            uow,
            actor,
            schemas.CollectionCreate(title="Solstice", slug="solstice"),
            correlation_id="setup",
        )
        await service.add_collection_product(
            uow,
            actor,
            edit.id,
            schemas.CollectionMembershipInput(
                expected_version=edit.version, product_id=row.id, position=0
            ),
            correlation_id="setup",
        )
        await service.publish_collection(uow, actor, edit.id, edit.version, correlation_id="setup")
        now = utc_now()
        cutoff = now + timedelta(minutes=2)
        await service.schedule_collection(
            uow,
            actor,
            edit.id,
            schemas.CollectionSchedule(
                expected_version=edit.version, starts_at=now, ends_at=cutoff
            ),
            correlation_id="setup",
        )

    monkeypatch.setattr(read_service, "utc_now", lambda: now)
    for _ in range(2):
        async with SqlAlchemyUnitOfWork(factory) as uow:
            reader = await read_service.CatalogueReader.open(uow, cache, "test")
            tree = await reader.categories()
            assert [b.slug for b in tree[0].children[0].breadcrumbs] == ["clothes", "outer"]
            assert (await reader.collection("solstice")).product_ids == (row.id,)
            for word in ("linen", "outerwear", "solstice"):
                page = await reader.products(
                    schemas.CatalogueQuery(
                        q=word, category=("clothes",), size=("s",), colour=("navy",)
                    )
                )
                assert [p.id for p in page.items] == [row.id]
            assert (
                await reader.products(schemas.CatalogueQuery(size=("m",), colour=("navy",)))
            ).total == 0
            empty = await reader.products(schemas.CatalogueQuery(page=2, page_size=1))
            assert empty.total == 1 and empty.items == ()
            assert await reader.product("coat") == schemas.CanonicalProduct(slug="winter-coat")
            detail = await reader.product("winter-coat")
            assert isinstance(detail, schemas.ProductDetail) and len(detail.variants) == 2
            assert set(detail.variants[0].model_dump()) == {"id", "name", "selections"}
            with pytest.raises(ProductNotFoundError):
                await reader.product(draft.slug)

    now = cutoff
    async with SqlAlchemyUnitOfWork(factory) as uow:
        reader = await read_service.CatalogueReader.open(uow, cache, "test")
        assert not await reader.collections(False)
        assert (await reader.products(schemas.CatalogueQuery(q="solstice"))).total == 0
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await service.archive_product(uow, actor, row.id, row.version, correlation_id="archive")
    async with SqlAlchemyUnitOfWork(factory) as uow:
        reader = await read_service.CatalogueReader.open(uow, cache, "test")
        for slug in ("coat", "winter-coat"):
            with pytest.raises(ProductNotFoundError):
                await reader.product(slug)


async def test_newest_ties_and_category_visibility(
    database_connection: AsyncConnection, fake_redis: Redis, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Page equal publication times by UUID and exclude scheduled, expired or hidden products."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    cache = CacheClient[object](fake_redis)
    start = utc_now() + timedelta(days=1)
    end = start + timedelta(hours=1)
    ids = []
    async with SqlAlchemyUnitOfWork(factory) as uow:
        actor = await admin(uow)
        root = await service.create_category(
            uow,
            actor,
            schemas.CategoryCreate(name="Coats", slug="coats", position=0),
            correlation_id="setup",
        )
        for slug in ("linen-coat", "wool-coat"):
            row = await garment(uow, actor, slug, root.id)
            ids.append(row.id)
            await service.create_variant(
                uow,
                actor,
                row.id,
                schemas.VariantCreate(expected_version=row.version, sku=slug),
                correlation_id="setup",
            )
            await service.schedule_product(
                uow,
                actor,
                row.id,
                schemas.ProductSchedule(expected_version=row.version, starts=start, ends=end),
                correlation_id="setup",
            )
            await service.publish_product(uow, actor, row.id, row.version, correlation_id="setup")
    now = start - timedelta(seconds=1)
    monkeypatch.setattr(read_service, "utc_now", lambda: now)

    async def page(number: int) -> schemas.CataloguePage[schemas.ProductSummary]:
        """Issue a new request against the same cache."""
        async with SqlAlchemyUnitOfWork(factory) as uow:
            reader = await read_service.CatalogueReader.open(uow, cache, "test")
            return await reader.products(
                schemas.CatalogueQuery(page=number, page_size=1, sort="newest")
            )

    assert (await page(1)).total == 0
    now = start
    assert [(await page(n)).items[0].id for n in (1, 2)] == sorted(ids)
    now = end
    assert (await page(1)).total == 0
    now = start
    async with SqlAlchemyUnitOfWork(factory) as uow:
        await service.set_category_active(
            uow,
            actor,
            root.id,
            is_active=False,
            expected_version=root.version,
            correlation_id="hide",
        )
    assert (await page(1)).total == 0
