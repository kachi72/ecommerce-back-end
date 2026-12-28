from unittest.mock import AsyncMock, MagicMock, Mock, patch
from uuid import uuid4

import pytest

from ekumidayomi.catalogue import cache
from ekumidayomi.catalogue.model import CatalogueCacheState
from ekumidayomi.catalogue.ports import CatalogueProjectionInvalidator
from ekumidayomi.db.uow import UnitOfWork


async def test_overflow_is_atomic() -> None:
    """If one counter is exhausted neither counter can be advanced."""
    uow = Mock(spec=UnitOfWork)
    uow.session.no_autoflush = MagicMock()
    uow.session.get = AsyncMock(
        return_value=CatalogueCacheState(
            id=1,
            taxonomy_generation=1,
            collection_generation=1,
            product_generation=cache.MAX_GENERATION,
        )
    )
    uow.session.execute = AsyncMock()
    with pytest.raises(OverflowError):
        await cache.bump(uow, "taxonomy")
    uow.session.execute.assert_not_awaited()
    uow.after_commit.assert_not_called()


async def test_downstream_product_change_leaves_commit_to_caller() -> None:
    """A commerce writer can invalidate product projections using its existing UoW."""
    uow = Mock(spec=UnitOfWork)
    invalidator: CatalogueProjectionInvalidator = cache.CatalogueInvalidator()
    with patch.object(cache, "bump", new_callable=AsyncMock) as bump:
        await invalidator.product_changed(uow, uuid4())
        bump.assert_awaited_once_with(uow, "products")
    uow.commit.assert_not_called()
