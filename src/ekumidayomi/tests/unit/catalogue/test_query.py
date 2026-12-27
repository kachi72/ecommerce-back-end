import pytest
from pydantic import ValidationError

from ekumidayomi.catalogue.cache import catalogue_key
from ekumidayomi.catalogue.query import CatalogueQuery


def test_equivalent_queries_share_only_their_versioned_key() -> None:
    """Equivalent filters share a key within one scope, environment and visibility state."""
    left = CatalogueQuery(q=" LINEN   Coats ", size=("M", "s", "m"))
    right = CatalogueQuery(q="linen coats", size=("s", "m"))
    assert left == right
    payload = right.model_dump(mode="json")
    key = catalogue_key("test", "product-list", payload, "1")
    assert key == catalogue_key("test", "product-list", left.model_dump(mode="json"), "1")
    assert key != catalogue_key("test", "product-list", payload, "2")
    assert key != catalogue_key("test", "product-detail", payload, "1")
    assert "linen" not in key.render() and key.version == 1


@pytest.mark.parametrize(
    "fields",
    [
        {"page": 0},
        {"page_size": 101},
        {"sort": "price"},
        {"q": "x" * 201},
        {"size": ["m"] * 31},
        {"rating_min": 2},
        {"published_from": "2030-01-01"},
        {"created_from": "2030-02-01T00:00Z", "created_before": "2030-01-01T00:00Z"},
    ],
)
def test_invalid_filters(fields: dict[str, object]) -> None:
    """Reject oversized, contradictory and unsupported requests."""
    with pytest.raises(ValidationError):
        CatalogueQuery.model_validate(fields)
