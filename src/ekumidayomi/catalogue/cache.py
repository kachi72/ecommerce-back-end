import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Literal, override
from uuid import UUID

import sqlalchemy as sa
from pydantic import TypeAdapter, ValidationError

from ekumidayomi.cache.client import CacheClient, CacheOutcome
from ekumidayomi.cache.keys import CacheKey
from ekumidayomi.catalogue.model import CatalogueCacheState, Collection, CollectionProduct, Product
from ekumidayomi.catalogue.ports import CatalogueProjectionInvalidator
from ekumidayomi.catalogue.settings import CatalogueSettings
from ekumidayomi.core.observability import Metrics
from ekumidayomi.db.uow import UnitOfWork

type Scope = Literal[
    "category-tree", "collections", "collection-detail", "product-list", "product-detail"
]
type Family = Literal["taxonomy", "collections", "products"]
MAX_GENERATION = 2**63 - 1


@dataclass(frozen=True, slots=True)
class CatalogueGeneration:
    """Identify one committed version of each catalogue projection family."""

    taxonomy: int
    collections: int
    products: int

    def token(self, scope: Scope, boundary: datetime | None) -> str:
        """Include every write and clock transition that can affect this scope."""
        if scope == "category-tree":
            return str(self.taxonomy)
        clock = boundary.isoformat() if boundary else "-"
        if scope == "product-detail":
            return f"{self.taxonomy}:{self.products}:{clock}"
        return f"{self.taxonomy}:{self.collections}:{self.products}:{clock}"


async def bump(uow: UnitOfWork, family: Family) -> None:
    """Serialize generation increments and preserve the caller's transaction boundary."""
    with uow.session.no_autoflush:
        row = await uow.session.get(
            CatalogueCacheState, 1, with_for_update=True, populate_existing=True
        )
    if row is None:
        raise RuntimeError("Missing catalogue cache seed")
    fields = {
        "taxonomy": ("taxonomy_generation", "product_generation"),
        "collections": ("collection_generation",),
        "products": ("product_generation",),
    }[family]
    if any(getattr(row, field) >= MAX_GENERATION for field in fields):
        raise OverflowError("Catalogue cache generation exhausted")
    previous_taxonomy = row.taxonomy_generation
    with uow.session.no_autoflush:
        await uow.session.execute(
            sa.update(CatalogueCacheState)
            .where(CatalogueCacheState.id == 1)
            .values({field: getattr(CatalogueCacheState, field) + 1 for field in fields})
            .execution_options(synchronize_session=False)
        )
    cleanup = uow.session.info.get("catalogue_cleanup")
    if family == "taxonomy" and isinstance(cleanup, CatalogueCleanup):
        key = catalogue_key(cleanup.environment, "category-tree", {}, str(previous_taxonomy))
        uow.after_commit(lambda: cleanup.delete(key))


@dataclass(frozen=True, slots=True)
class CatalogueCleanup:
    """Delete a known obsolete navigation key after a successful category commit."""

    client: CacheClient[object]
    environment: str

    async def delete(self, key: CacheKey) -> None:
        """Use the bounded fail-open Redis client for best-effort cleanup."""
        await self.client.delete(key)


class CatalogueInvalidator(CatalogueProjectionInvalidator):
    """Apply the shared product generation to downstream changes."""

    @override
    async def product_changed(self, uow: UnitOfWork, product_id: UUID) -> None:
        """Invalidate affected searches, editorial memberships and product details."""
        await bump(uow, "products")


async def visibility_state(
    uow: UnitOfWork, now: datetime
) -> tuple[CatalogueGeneration, datetime | None, datetime | None]:
    """Read catalogue writes and scheduled transitions in the request's database snapshot."""
    dates = sa.union_all(
        *(
            sa.select(column.label("at")).where(column.is_not(None))
            for column in (
                Product.publish_starts_at,
                Product.publish_ends_at,
                Collection.publish_starts_at,
                Collection.publish_ends_at,
                CollectionProduct.visible_starts_at,
                CollectionProduct.visible_ends_at,
            )
        )
    ).subquery()
    previous, following = (
        await uow.session.execute(
            sa.select(
                sa.func.max(dates.c.at).filter(dates.c.at <= now),
                sa.func.min(dates.c.at).filter(dates.c.at > now),
            )
        )
    ).one()
    t, c, p = (
        await uow.session.execute(
            sa.select(
                CatalogueCacheState.taxonomy_generation,
                CatalogueCacheState.collection_generation,
                CatalogueCacheState.product_generation,
            ).where(CatalogueCacheState.id == 1)
        )
    ).one()
    return CatalogueGeneration(t, c, p), previous, following


def catalogue_key(environment: str, scope: str, query: object, state: str) -> CacheKey:
    """Hash the canonical public request and the observed visibility state."""
    raw = json.dumps([state, query], separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return CacheKey(environment, "catalogue", 2, scope, sha256(raw.encode()).hexdigest()[:40])


async def cached[T](
    client: CacheClient[object],
    key: CacheKey,
    adapter: TypeAdapter[T],
    loader: Callable[[], Awaitable[T]],
    *,
    scope: Scope,
    settings: CatalogueSettings,
    metrics: Metrics,
) -> T:
    """Use a fail-open Redis reader and validate each decoded public response."""
    loaded: list[T] = []

    def observe(outcome: CacheOutcome) -> None:
        """Count operations using only fixed scope and outcome labels."""
        metrics.increment("catalogue.cache", labels={"kind": scope, "outcome": outcome})

    async def load_json() -> object:
        """Keep the typed result if the cache codec cannot store its representation."""
        observe("load")
        value = await loader()
        loaded.append(value)
        return adapter.dump_python(value, mode="json")

    try:
        ttl = {
            "category-tree": settings.category_ttl,
            "collection-detail": settings.collection_ttl,
            "collections": settings.collection_ttl,
            "product-list": settings.list_ttl,
            "product-detail": settings.detail_ttl,
        }[scope]
        raw = await client.get_or_load(
            key,
            load_json,
            ttl_seconds=ttl,
            lease_ms=settings.lease_ms,
            wait_ms=settings.wait_ms,
            observe=observe,
        )
    except ValueError:
        if loaded:
            return loaded[0]
        raise
    try:
        return adapter.validate_python(raw)
    except ValidationError:
        observe("corrupt")
        observe("load")
        await client.delete(key)
        return await loader()
