"""Verify canonical public search responses against the SQL reader."""

from httpx import AsyncClient, QueryParams
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.catalogue import repository, schemas
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.conftest import CatalogueCase


async def test_filters_and_cached_bytes(
    catalogue_case: CatalogueCase,
    catalogue_http: AsyncClient,
    database_connection: AsyncConnection,
) -> None:
    """Require one selectable variant to satisfy every option filter on a matching card."""
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    url = "/api/v1/catalogue/products"
    for params, count in (
        ("q=%20LINEN%20&category=clothes&collection=summer-edit&tag=TAILORED", 1),
        ("colour=Navy&size=M&length=long&season=SUMMER&label=new&label=limited", 1),
        ("colour=Navy&size=M&length=short", 0),
        ("label=exclusive", 0),
        ("created_from=2000-01-01T00:00:00Z&published_before=2000-01-02T00:00:00Z", 0),
        ("published_from=2000-01-01T00:00:00Z&sort=newest", 1),
        ("sort=editorial&page=2&page_size=1", 1),
    ):
        fields = QueryParams(params)
        query = schemas.CatalogueQuery.model_validate(
            {
                key: fields.get_list(key)
                if key
                in {"category", "collection", "tag", "colour", "size", "length", "season", "label"}
                else fields[key]
                for key in fields
            }
        )
        async with SqlAlchemyUnitOfWork(factory) as uow:
            expected = await repository.search_products(uow, query, utc_now())
            assert expected.total == count
            ids = [item.id for item in expected.items]
            assert ids == ([catalogue_case.product] if count and query.page == 1 else [])
        cold = await catalogue_http.get(url, params=fields)
        warm = await catalogue_http.get(url, params=list(reversed(fields.multi_items())))
        assert cold.status_code == warm.status_code == 200
        assert cold.content == warm.content == expected.model_dump_json().encode()
    assert (await catalogue_http.get(url, params={"unsupported": "value"})).status_code == 422
