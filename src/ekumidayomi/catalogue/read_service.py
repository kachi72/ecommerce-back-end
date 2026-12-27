from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import sqlalchemy as sa
from pydantic import TypeAdapter

from ekumidayomi.cache.client import CacheClient
from ekumidayomi.catalogue import repository as repo
from ekumidayomi.catalogue import schemas
from ekumidayomi.catalogue.cache import cached, catalogue_key, visibility_state
from ekumidayomi.catalogue.errors import CollectionNotFoundError
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import UnitOfWork


@dataclass(frozen=True)
class CatalogueReader:
    """Serve each request from a single visibility snapshot."""

    uow: UnitOfWork
    cache: CacheClient[object]
    environment: str
    now: datetime
    state: str
    next_transition: datetime | None

    @property
    def budget(self) -> int:
        """Compute the remaining HTTP cache lifetime when preparing the response headers."""
        if self.next_transition is None:
            return 180
        remaining = (self.next_transition - utc_now()).total_seconds()
        return max(0, min(180, int(remaining)))

    @classmethod
    async def open(
        cls, uow: UnitOfWork, cache: CacheClient[object], environment: str
    ) -> CatalogueReader:
        """Set isolation before the first query and capture its clock once."""
        await uow.session.execute(
            sa.text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        )
        now = utc_now()
        state, next_transition = await visibility_state(uow, now)
        return cls(uow, cache, environment, now, state, next_transition)

    async def _read[T](
        self,
        scope: str,
        request: object,
        adapter: TypeAdapter[T],
        loader: Callable[[], Awaitable[T]],
    ) -> T:
        """Read or populate the public projection under its scoped key."""
        key = catalogue_key(self.environment, scope, request, self.state)
        return await cached(self.cache, key, adapter, loader)

    async def categories(self) -> tuple[schemas.CategoryNode, ...]:
        """Return the visible navigation hierarchy."""
        return await self._read(
            "category-tree",
            {},
            TypeAdapter(tuple[schemas.CategoryNode, ...]),
            lambda: repo.navigation(self.uow),
        )

    async def collections(self, homepage: bool) -> tuple[schemas.CollectionSummary, ...]:
        """List published or homepage-featured editorial collections."""
        return await self._read(
            "collections",
            homepage,
            TypeAdapter(tuple[schemas.CollectionSummary, ...]),
            lambda: repo.public_collections(self.uow, self.now, homepage=homepage),
        )

    async def collection(self, slug: str) -> schemas.CollectionView:
        """Load the editorial description and its ordered visible product IDs."""

        async def load() -> schemas.CollectionView:
            """Map missing and unpublished collections to the same public error."""
            value = await repo.public_collection_view(self.uow, slug, self.now)
            if value is None:
                raise CollectionNotFoundError()
            return value

        return await self._read(
            "collection-detail", slug, TypeAdapter(schemas.CollectionView), load
        )

    async def products(
        self, query: schemas.CatalogueQuery
    ) -> schemas.CataloguePage[schemas.ProductSummary]:
        """Search published products using the normalized request."""
        return await self._read(
            "product-list",
            query.model_dump(mode="json"),
            TypeAdapter(schemas.CataloguePage[schemas.ProductSummary]),
            lambda: repo.search_products(self.uow, query, self.now),
        )

    async def product(self, slug: str) -> schemas.ProductDetail | schemas.CanonicalProduct:
        """Return visible detail or a canonical redirect destination."""
        return await self._read(
            "product-detail",
            slug,
            TypeAdapter(schemas.ProductDetail | schemas.CanonicalProduct),
            lambda: repo.storefront_product(self.uow, slug, self.now),
        )
