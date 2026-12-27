from typing import override
from uuid import UUID

from ekumidayomi.catalogue.ports import VariantReferenceChecker


class PreOrdersVariantReferenceChecker(VariantReferenceChecker):
    """Provide the catalogue answer while the application has no order-writing workflow."""

    @override
    async def is_referenced_by_order(self, variant_id: UUID) -> bool:
        """Return false while order snapshots cannot exist."""
        return False


def get_variant_reference_checker() -> VariantReferenceChecker:
    """Select the order-history adapter for this release."""
    return PreOrdersVariantReferenceChecker()
