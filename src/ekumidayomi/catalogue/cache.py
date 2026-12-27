import json
from collections.abc import Awaitable, Callable
from datetime import datetime
from hashlib import sha256

import sqlalchemy as sa
from pydantic import TypeAdapter, ValidationError

from ekumidayomi.audit.model import AuditRecord
from ekumidayomi.cache.client import CacheClient
from ekumidayomi.cache.keys import CacheKey
from ekumidayomi.catalogue.model import Collection, CollectionProduct, Product
from ekumidayomi.db.uow import UnitOfWork


async def visibility_state(uow: UnitOfWork, now: datetime) -> tuple[str, datetime | None]:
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
    writes = (
        sa.select(sa.func.count())
        .where(AuditRecord.action.startswith("catalogue."))
        .scalar_subquery()
    )
    count, previous, following = (
        await uow.session.execute(
            sa.select(
                writes,
                sa.func.max(dates.c.at).filter(dates.c.at <= now),
                sa.func.min(dates.c.at).filter(dates.c.at > now),
            )
        )
    ).one()
    state = f"{count}:{previous.isoformat() if previous else '-'}"
    return state, following


def catalogue_key(environment: str, scope: str, query: object, state: str) -> CacheKey:
    """Hash the canonical public request and the observed visibility state."""
    raw = json.dumps([state, query], separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return CacheKey(environment, "catalogue", 1, scope, sha256(raw.encode()).hexdigest()[:40])


async def cached[T](
    client: CacheClient[object],
    key: CacheKey,
    adapter: TypeAdapter[T],
    loader: Callable[[], Awaitable[T]],
) -> T:
    """Use a fail-open Redis reader and validate each decoded public response."""
    loaded: list[T] = []

    async def load_json() -> object:
        """Keep the typed result if the cache codec cannot store its representation."""
        value = await loader()
        loaded.append(value)
        return adapter.dump_python(value, mode="json")

    try:
        raw = await client.get_or_load(key, load_json, ttl_seconds=60)
    except ValueError:
        if loaded:
            return loaded[0]
        raise
    try:
        return adapter.validate_python(raw)
    except ValidationError:
        await client.delete(key)
        return await loader()
