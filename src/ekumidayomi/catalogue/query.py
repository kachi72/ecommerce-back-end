from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from ekumidayomi.catalogue.normalization import normalize_label, normalize_slug
from ekumidayomi.core.types import require_utc


def _term(value: str) -> str:
    """Fold whitespace and case for a literal search or named filter."""
    return normalize_label(value, maximum=200).casefold()


def _unique[T](values: tuple[T, ...]) -> tuple[T, ...]:
    """Deduplicate bounded query values in a deterministic order."""
    return tuple(sorted(set(values), key=str))


type Term = Annotated[str, Field(max_length=200), AfterValidator(_term)]
type SlugTerm = Annotated[str, Field(max_length=120), AfterValidator(normalize_slug)]
type Instant = Annotated[AwareDatetime, AfterValidator(require_utc)]


class CatalogueQuery(BaseModel):
    """Describe a bounded page of anonymous storefront search results."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=24, ge=1, le=100)
    q: Term | None = None
    category: Annotated[tuple[SlugTerm, ...], Field(max_length=30), AfterValidator(_unique)] = ()
    collection: Annotated[tuple[SlugTerm, ...], Field(max_length=30), AfterValidator(_unique)] = ()
    tag: Annotated[tuple[Term, ...], Field(max_length=30), AfterValidator(_unique)] = ()
    option_value: Annotated[tuple[UUID, ...], Field(max_length=30), AfterValidator(_unique)] = ()
    colour: Annotated[tuple[Term, ...], Field(max_length=30), AfterValidator(_unique)] = ()
    size: Annotated[tuple[Term, ...], Field(max_length=30), AfterValidator(_unique)] = ()
    length: Annotated[tuple[Term, ...], Field(max_length=30), AfterValidator(_unique)] = ()
    season: Annotated[tuple[Term, ...], Field(max_length=30), AfterValidator(_unique)] = ()
    label: Annotated[
        tuple[Literal["new", "limited", "exclusive"], ...],
        Field(max_length=30),
        AfterValidator(_unique),
    ] = ()
    created_from: Instant | None = None
    created_before: Instant | None = None
    published_from: Instant | None = None
    published_before: Instant | None = None
    sort: Literal["editorial", "newest"] = "editorial"

    @model_validator(mode="after")
    def check_ranges(self) -> Self:
        """Reject empty or reversed creation and publication windows."""
        for start, end in (
            (self.created_from, self.created_before),
            (self.published_from, self.published_before),
        ):
            if start is not None and end is not None and start >= end:
                raise ValueError("range start must precede the exclusive end")
        return self
