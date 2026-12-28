"""Check storefront visibility across committed lifecycle transitions."""

from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.catalogue import service
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.conftest import CatalogueCase


async def test_slug_and_publication_lifecycle(
    catalogue_case: CatalogueCase,
    catalogue_http: AsyncClient,
    database_connection: AsyncConnection,
    fake_redis: Redis,
) -> None:
    """Withdraw both URLs immediately with old cache entries present or evicted."""
    case = catalogue_case
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    products = "/api/v1/catalogue/products"
    old, new = f"{products}/coat", f"{products}/linen-coat"
    assert (await catalogue_http.get(old)).json()["id"] == str(case.product)
    async with SqlAlchemyUnitOfWork(factory) as uow:
        row = await service.change_product_slug(
            uow, case.actor, case.product, case.version, "linen-coat", correlation_id="rename"
        )
        version = row.version

    for transition in (service.unpublish_product, service.archive_product):
        redirect = await catalogue_http.get(old, follow_redirects=False)
        assert redirect.status_code == 308 and redirect.headers["location"] == new
        current = await catalogue_http.get(redirect.headers["location"])
        assert current.status_code == 200 and current.json()["media"] == []
        assert [v["id"] for v in current.json()["variants"]] == [str(case.variant)]
        async with SqlAlchemyUnitOfWork(factory) as uow:
            row = await transition(uow, case.actor, case.product, version, correlation_id="hide")
            version = row.version
        for cold in (False, True):
            if cold:
                await fake_redis.flushdb()
            for url in (old, new):
                hidden = await catalogue_http.get(url, follow_redirects=False)
                assert hidden.status_code == 404
                assert hidden.json()["error"]["code"] == "catalogue_product_not_found"
            assert (await catalogue_http.get(products)).json()["items"] == []
        if transition is service.unpublish_product:
            async with SqlAlchemyUnitOfWork(factory) as uow:
                row = await service.publish_product(
                    uow, case.actor, case.product, version, correlation_id="restore"
                )
                version = row.version
