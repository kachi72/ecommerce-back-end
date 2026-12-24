from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from ekumidayomi.catalogue.errors import ProductWindowError
from ekumidayomi.catalogue.schemas import ProductSchedule
from ekumidayomi.catalogue.service import assess_publication
from ekumidayomi.catalogue.types import product_is_public


def test_readiness_reports_all_missing_requirements_in_order() -> None:
    """Content, category reachability and enabled downstream checks each contribute evidence."""
    empty = assess_publication(
        name=" ",
        short_description="",
        description="",
        primary_active=False,
        require_variant=True,
        require_media=True,
    )
    assert empty.missing == (
        "description",
        "image",
        "name",
        "primary_category",
        "short_description",
        "variant",
    )
    for require, available, missing in (
        (False, False, ()),
        (True, False, ("image", "variant")),
        (True, True, ()),
    ):
        result = assess_publication(
            name="Dress",
            short_description="Linen",
            description="Full cut",
            primary_active=True,
            require_variant=require,
            active_variant=available,
            require_media=require,
            primary_image=available,
        )
        assert result.missing == missing


@pytest.mark.parametrize(
    ("status", "active", "archived", "offset", "visible"),
    [
        ("published", True, False, -1, False),
        ("published", True, False, 0, True),
        ("published", True, False, 1, False),
        ("published", False, False, 0, False),
        ("draft", True, False, 0, False),
        ("archived", True, True, 0, False),
    ],
)
def test_visibility(status: str, active: bool, archived: bool, offset: int, visible: bool) -> None:
    """Include the start instant and exclude the end, inactive branches and non-public states."""
    start = datetime(2030, 1, 1, tzinfo=UTC)
    assert (
        product_is_public(
            status=status,
            archived_at=start if archived else None,
            primary_active=active,
            starts=start,
            ends=start + timedelta(days=1),
            at=start + timedelta(days=offset),
        )
        is visible
    )


def test_schedule_bounds() -> None:
    """Reject naive timestamps and an empty publication window."""
    now = datetime(2030, 1, 1, tzinfo=UTC)
    with pytest.raises(ProductWindowError):
        ProductSchedule(expected_version=1, starts=now, ends=now)
    with pytest.raises(ValidationError):
        ProductSchedule(expected_version=1, starts=now.replace(tzinfo=None), ends=None)
