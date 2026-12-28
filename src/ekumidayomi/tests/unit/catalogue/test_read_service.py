from datetime import timedelta
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from ekumidayomi.cache.client import CacheClient
from ekumidayomi.catalogue import read_service, repository, schemas
from ekumidayomi.catalogue.cache import CatalogueGeneration
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import UnitOfWork


@pytest.mark.parametrize("offline", [False, True])
async def test_cached_projection(fake_redis: Redis, offline: bool) -> None:
    """Reuse warm JSON, or load from PostgreSQL each time when Redis is down."""
    now = utc_now()
    uow = Mock(spec=UnitOfWork)
    uow.session.execute = AsyncMock()
    redis = fake_redis
    if offline:
        redis = Mock(spec=Redis)
        redis.get = AsyncMock(side_effect=RedisConnectionError())
    card = schemas.ProductSummary(id=uuid4(), slug="dress", name="Dress", short_description="Linen")
    page = schemas.CataloguePage[schemas.ProductSummary](
        items=(card,), page=1, page_size=24, total=1
    )
    query = schemas.CatalogueQuery()
    with (
        patch.object(read_service, "utc_now", return_value=now) as clock,
        patch.object(
            read_service,
            "visibility_state",
            new=AsyncMock(return_value=(CatalogueGeneration(1, 1, 1), None, None)),
        ),
        patch.object(repository, "search_products", new=AsyncMock(return_value=page)) as load,
    ):
        reader = await read_service.CatalogueReader.open(uow, CacheClient[object](redis), "test")
        for _ in range(2):
            result = await reader.products(query)
            assert result.items == (card,) and not card.media
            assert (
                not card.price.available
                and not card.availability.available
                and not card.rating.available
            )
        assert load.await_count == (2 if offline else 1)
        load.assert_awaited_with(uow, query, now)
        clock.assert_called_once_with()
    uow.commit.assert_not_called()


def test_slow_read_reduces_remaining_http_cache_lifetime() -> None:
    """A response served near or after a scheduled cutoff must expire on time."""
    now = utc_now()
    boundary = now + timedelta(seconds=12)
    reader = read_service.CatalogueReader(
        Mock(spec=UnitOfWork),
        Mock(spec=CacheClient),
        "test",
        now,
        CatalogueGeneration(1, 1, 1),
        None,
        boundary,
    )
    with patch.object(read_service, "utc_now", side_effect=[now + timedelta(seconds=5), boundary]):
        assert reader.budget == 7
        assert reader.budget == 0
