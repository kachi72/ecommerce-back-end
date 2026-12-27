from uuid import uuid4

import pytest
from pydantic import ValidationError

from ekumidayomi.catalogue import errors, schemas
from ekumidayomi.catalogue import variants as rules


def test_normalization() -> None:
    """Preserve display-label independence and apply strict SKU and swatch limits."""
    assert rules.normalize_sku(" \uff41\uff42-10 ") == "AB-10"
    assert rules.normalize_option_name("  Sleeve   Length ") == "sleeve length"
    assert rules.normalize_option_value(" \uff2e\uff21\uff36\uff39 ") == "navy"
    assert rules.normalize_swatch("#11aabb") == "#11AABB"
    assert rules.normalize_swatch(None) is None
    with pytest.raises(errors.SwatchInvalidError):
        rules.normalize_swatch("blue")
    for value in ("", "ß", "a", "a/b", "A" * 65):
        with pytest.raises(errors.SkuInvalidError):
            rules.normalize_sku(value)


def test_selection_keys_and_input() -> None:
    """Reject repeated options and client-supplied keys; ordering cannot change identity."""
    a, b = rules.OptionSelection(uuid4(), uuid4()), rules.OptionSelection(uuid4(), uuid4())
    assert rules.combination_key((a, b)) == rules.combination_key((b, a))
    assert rules.combination_key(()) == "default"
    with pytest.raises(errors.VariantSelectionIncompleteError):
        rules.combination_key((a, a))
    with pytest.raises(ValidationError):
        schemas.VariantCreate.model_validate(
            {"expected_version": 1, "sku": "XX", "combination_key": "injected"}
        )


def test_matrix_limits_and_order() -> None:
    """Check display order, the default row and bounds before allocating combinations."""
    a, b = uuid4(), uuid4()
    axis = rules.OptionMatrixInput(uuid4(), (b, a))
    assert rules.variant_matrix(()) == ((),)
    assert rules.variant_matrix((axis,)) == ((b,), (a,))
    for values in ((), (a, a)):
        with pytest.raises(errors.VariantSelectionInvalidError):
            rules.variant_matrix((rules.OptionMatrixInput(uuid4(), values),))
    with pytest.raises(errors.VariantLimitError):
        rules.variant_matrix(
            tuple(
                rules.OptionMatrixInput(uuid4(), tuple(uuid4() for _ in range(15)))
                for _ in range(2)
            )
        )
