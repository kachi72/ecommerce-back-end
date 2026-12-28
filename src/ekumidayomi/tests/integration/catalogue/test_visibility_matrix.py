"""Compare SQL and HTTP visibility at a fixed instant."""

from datetime import timedelta

import pytest
import sqlalchemy as sa
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.catalogue import read_service, repository, schemas
from ekumidayomi.catalogue.model import (
    Category,
    Collection,
    CollectionProduct,
    Product,
    ProductVariant,
)
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.conftest import CatalogueCase


@pytest.mark.parametrize(
    ("state", "product_visible", "collection_visible", "member_visible"),
    [
        ("published", True, True, True),
        ("draft", False, True, False),
        ("archived", False, True, False),
        ("future_product", False, True, False),
        ("expired_product", False, True, False),
        ("inactive_primary", False, True, False),
        ("inactive_ancestor", False, True, False),
        ("inactive_variant", False, True, False),
        ("draft_collection", True, False, False),
        ("future_collection", True, False, False),
        ("expired_collection", True, False, False),
        ("future_member", True, True, False),
        ("expired_member", True, True, False),
    ],
)
async def test_visibility(
    state: str,
    product_visible: bool,
    collection_visible: bool,
    member_visible: bool,
    catalogue_case: CatalogueCase,
    catalogue_http: AsyncClient,
    database_connection: AsyncConnection,
    fake_redis: Redis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Check isolated persisted states before and after populating the cache."""
    case = catalogue_case
    now = utc_now()
    future = now + timedelta(hours=1)
    monkeypatch.setattr(read_service, "utc_now", lambda: now)
    product = sa.update(Product).where(Product.id == case.product)
    group = sa.update(Collection).where(Collection.id == case.collection)
    member = sa.update(CollectionProduct).where(CollectionProduct.id == case.member)
    states = {
        "draft": product.values(status="draft"),
        "archived": product.values(status="archived", archived_at=now),
        "future_product": product.values(publish_starts_at=future),
        "expired_product": product.values(publish_ends_at=now),
        "inactive_primary": sa.update(Category)
        .where(Category.id == case.child)
        .values(is_active=False),
        "inactive_ancestor": sa.update(Category)
        .where(Category.id == case.root)
        .values(is_active=False),
        "inactive_variant": sa.update(ProductVariant)
        .where(ProductVariant.id == case.variant)
        .values(is_active=False),
        "draft_collection": group.values(status="draft"),
        "future_collection": group.values(publish_starts_at=future),
        "expired_collection": group.values(publish_ends_at=now),
        "future_member": member.values(visible_starts_at=future),
        "expired_member": member.values(visible_ends_at=now),
    }
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as uow:
        if state in states:
            await uow.session.execute(states[state])
            await uow.commit()
        assert (await repository.search_products(uow, schemas.CatalogueQuery(), now)).total == int(
            product_visible
        )
        editorial = await repository.public_collection_view(uow, "summer-edit", now)
        assert (editorial is not None) == collection_visible
        if editorial is not None:
            assert editorial.product_ids == ((case.product,) if member_visible else ())

    await fake_redis.flushdb()
    base = "/api/v1/catalogue"
    for _ in range(2):
        detail = await catalogue_http.get(f"{base}/products/coat")
        assert detail.status_code == (200 if product_visible else 404)
        page = await catalogue_http.get(f"{base}/products", params={"collection": "summer-edit"})
        assert page.status_code == 200
        assert [p["id"] for p in page.json()["items"]] == (
            [str(case.product)] if member_visible else []
        )
        response = await catalogue_http.get(f"{base}/collections/summer-edit")
        assert response.status_code == (200 if collection_visible else 404)
        if collection_visible:
            assert response.json()["product_ids"] == ([str(case.product)] if member_visible else [])
