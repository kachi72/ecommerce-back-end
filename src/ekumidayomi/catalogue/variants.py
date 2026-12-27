import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product
from math import prod
from uuid import UUID

from ekumidayomi.catalogue import errors
from ekumidayomi.catalogue.normalization import normalize_label

SKU_PATTERN = re.compile(r"[A-Z0-9][A-Z0-9._-]{1,63}")
MAX_OPTIONS_PER_PRODUCT = 4
MAX_VALUES_PER_OPTION = 30
MAX_VARIANTS_PER_PRODUCT = 200


@dataclass(frozen=True)
class OptionSelection:
    """Identify one value and its owning option by durable IDs."""

    option_id: UUID
    value_id: UUID


@dataclass(frozen=True)
class OptionMatrixInput:
    """Supply one product option and its value IDs in display order."""

    option_id: UUID
    values: tuple[UUID, ...]


def normalize_sku(value: str) -> str:
    """Normalize compatibility forms, then validate an uppercase ASCII SKU."""
    clean = unicodedata.normalize("NFKC", value).strip()
    if not clean.isascii() or not SKU_PATTERN.fullmatch(clean.upper()):
        raise errors.SkuInvalidError()
    return clean.upper()


def _option_key(value: str, maximum: int) -> str:
    """Bound the normalized comparison key as well as its display label."""
    label = normalize_label(unicodedata.normalize("NFKC", value), maximum=maximum)
    return normalize_label(label.casefold(), maximum=maximum)


def normalize_option_name(value: str) -> str:
    """Return the per-product option name used in uniqueness checks."""
    return _option_key(value, 80)


def normalize_option_value(value: str) -> str:
    """Return the per-option value used in uniqueness checks."""
    return _option_key(value, 100)


def normalize_swatch(value: str | None) -> str | None:
    """Accept a six-digit hex colour or an absent swatch."""
    if value is None:
        return None
    if not re.fullmatch(r"#[a-fA-F0-9]{6}", value):
        raise errors.SwatchInvalidError()
    return value.upper()


def combination_key(selections: Sequence[OptionSelection]) -> str:
    """Encode option/value pairs in stable option-ID order, including the default variant."""
    if len({s.option_id for s in selections}) != len(selections):
        raise errors.VariantSelectionIncompleteError()
    return (
        ",".join(
            f"{s.option_id}:{s.value_id}" for s in sorted(selections, key=lambda s: s.option_id)
        )
        or "default"
    )


def variant_matrix(options: Sequence[OptionMatrixInput]) -> tuple[tuple[UUID, ...], ...]:
    """Validate dimensions and bound the Cartesian product before materializing combinations."""
    if not isinstance(options, Sequence) or isinstance(options, (str, bytes)):
        raise errors.VariantSelectionInvalidError()
    if len(options) > MAX_OPTIONS_PER_PRODUCT:
        raise errors.VariantLimitError()
    if len({o.option_id for o in options}) != len(options):
        raise errors.VariantSelectionInvalidError()
    for option in options:
        if not option.values or len(set(option.values)) != len(option.values):
            raise errors.VariantSelectionInvalidError()
        if len(option.values) > MAX_VALUES_PER_OPTION:
            raise errors.VariantLimitError()
    if prod(len(o.values) for o in options) > MAX_VARIANTS_PER_PRODUCT:
        raise errors.VariantLimitError()
    return tuple(product(*(o.values for o in options)))
