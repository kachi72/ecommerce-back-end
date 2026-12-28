from abc import abstractmethod
from typing import Protocol
from uuid import UUID

from ekumidayomi.db.uow import UnitOfWork


class VariantReferenceChecker(Protocol):
    """Ask the order-history owner whether a variant already has immutable references."""

    @abstractmethod
    async def is_referenced_by_order(self, variant_id: UUID) -> bool:
        """Return whether an order snapshot references this durable variant ID."""
        raise NotImplementedError


class CatalogueProjectionInvalidator(Protocol):
    """Refresh catalogue projections in the downstream writer's transaction."""

    @abstractmethod
    async def product_changed(self, uow: UnitOfWork, product_id: UUID) -> None:
        """Advance the projection version before the owning use case commits."""
        raise NotImplementedError
