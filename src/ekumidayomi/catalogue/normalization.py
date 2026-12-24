"""Stable catalogue identifiers and human-readable labels."""

import re
import unicodedata


def normalize_slug(value: str) -> str:
    """Fold case and accents into a hyphenated ASCII slug of 1 to 120 characters."""
    folded = unicodedata.normalize("NFKC", value).casefold()
    letters = "".join(
        char for char in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(char)
    )
    slug = re.sub(r"[^a-z0-9]+", "-", letters).strip("-")
    if not 1 <= len(slug) <= 120:
        raise ValueError("slug must contain 1 to 120 normalized characters")
    return slug


def normalize_label(value: str, *, maximum: int) -> str:
    """Normalize Unicode and whitespace, rejecting empty, oversized or NUL-containing labels."""
    label = " ".join(unicodedata.normalize("NFC", value).split())
    if not 1 <= len(label) <= maximum or "\x00" in label:
        raise ValueError(f"label must contain 1 to {maximum} display characters")
    return label
