"""Stable catalogue identifiers and human-readable labels."""

import re
import unicodedata


def normalize_slug(value: str, *, maximum: int = 120) -> str:
    """Fold a display slug into a bounded ASCII URL component."""
    folded = unicodedata.normalize("NFKC", value).casefold()
    letters = "".join(
        char for char in unicodedata.normalize("NFKD", folded) if not unicodedata.combining(char)
    )
    slug = re.sub(r"[^a-z0-9]+", "-", letters).strip("-")
    if not 1 <= len(slug) <= maximum:
        raise ValueError(f"slug must contain 1 to {maximum} normalized characters")
    return slug


def normalize_label(value: str, *, maximum: int) -> str:
    """Normalize Unicode and whitespace, rejecting empty, oversized or NUL-containing labels."""
    label = " ".join(unicodedata.normalize("NFC", value).split())
    if not 1 <= len(label) <= maximum or "\x00" in label:
        raise ValueError(f"label must contain 1 to {maximum} display characters")
    return label
