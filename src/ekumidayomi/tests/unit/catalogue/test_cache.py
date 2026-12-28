import asyncio
from datetime import UTC, datetime
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import TypeAdapter, ValidationError
from redis.asyncio import Redis
from redis.exceptions import ConnectionError as RedisConnectionError

from ekumidayomi.cache.client import CacheClient
from ekumidayomi.catalogue.cache import CatalogueGeneration, Scope, cached, catalogue_key
from ekumidayomi.catalogue.settings import CatalogueSettings
from ekumidayomi.core.observability import Metrics


def test_scope_dependencies() -> None:
    """Collection membership affects searches and collections but leaves product detail reusable."""
    clock = datetime(2027, 1, 1, tzinfo=UTC)
    first = CatalogueGeneration(1, 1, 1)
    changed = CatalogueGeneration(1, 2, 1)
    assert first.token("category-tree", None) == changed.token("category-tree", clock)
    assert first.token("product-detail", None) == changed.token("product-detail", None)
    scopes: tuple[Scope, ...] = ("product-list", "collections", "collection-detail")
    for scope in scopes:
        assert first.token(scope, None) != changed.token(scope, None)
        assert first.token(scope, None) != first.token(scope, clock)
    assert first.token("product-detail", clock) != first.token("product-detail", None)


@pytest.mark.parametrize(
    "fields",
    [
        {"list_ttl": 0},
        {"collection_ttl": 86401},
        {"wait_ms": -1},
        {"lease_ms": 30001},
    ],
)
def test_cache_settings_reject_unbounded_values(fields: dict[str, int]) -> None:
    """Reject settings outside the shared client's supported bounds during startup."""
    with pytest.raises(ValidationError):
        CatalogueSettings.model_validate(fields)


async def test_concurrent_fill_and_recovery(fake_redis: Redis) -> None:
    """Share concurrent fills and reload cached values that fail schema validation."""
    key = catalogue_key("test", "product-detail", "a-private-search-term", "1:1:-")
    client = CacheClient[object](fake_redis)
    metrics = Mock(spec=Metrics)
    calls = 0

    async def load() -> int:
        """Delay the loader long enough for a second reader to observe the live lease."""
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.05)
        return 7

    async def read() -> int:
        """Exercise catalogue serialization and the shared single-flight client."""
        return await cached(
            client,
            key,
            TypeAdapter(int),
            load,
            scope="product-detail",
            settings=CatalogueSettings(),
            metrics=metrics,
        )

    assert tuple(await asyncio.gather(read(), read())) == (7, 7)
    assert calls == 1
    await client.set(key, {"bad": True}, ttl_seconds=60)
    assert await read() == 7 and calls == 2
    observed = [call.kwargs["labels"] for call in metrics.increment.call_args_list]
    assert {labels["kind"] for labels in observed} == {"product-detail"}
    assert {labels["outcome"] for labels in observed} == {"hit", "miss", "load", "corrupt"}
    assert "private-search" not in key.render()


async def test_redis_outage_loads_the_database() -> None:
    """Fail open on a Redis read outage and report the bounded outcome."""
    redis = Mock(spec=Redis)
    redis.get = AsyncMock(side_effect=RedisConnectionError())
    metrics = Mock(spec=Metrics)
    result = await cached(
        CacheClient[object](redis),
        catalogue_key("test", "collections", False, "1"),
        TypeAdapter(int),
        AsyncMock(return_value=9),
        scope="collections",
        settings=CatalogueSettings(),
        metrics=metrics,
    )
    assert result == 9
    metrics.increment.assert_any_call(
        "catalogue.cache", labels={"kind": "collections", "outcome": "fail_open"}
    )
