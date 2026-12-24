from datetime import datetime
from enum import StrEnum

from ekumidayomi.core.types import require_utc


class ProductStatus(StrEnum):
    """Lifecycle values persisted in the product status string column."""

    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


def product_is_public(
    *,
    status: str,
    archived_at: datetime | None,
    primary_active: bool,
    starts: datetime | None,
    ends: datetime | None,
    at: datetime,
) -> bool:
    """Evaluate visibility at an instant using the inclusive start and exclusive end."""
    now = require_utc(at)
    return (
        status == ProductStatus.PUBLISHED
        and archived_at is None
        and primary_active
        and (starts is None or require_utc(starts) <= now)
        and (ends is None or now < require_utc(ends))
    )
