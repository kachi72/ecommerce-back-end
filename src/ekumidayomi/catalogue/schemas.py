"""Validated category commands and navigation views."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    field_validator,
    model_validator,
)

from ekumidayomi.catalogue import errors as product_errors
from ekumidayomi.catalogue import variants as rules
from ekumidayomi.catalogue.errors import CollectionOrderError, CollectionWindowError
from ekumidayomi.catalogue.model import Category
from ekumidayomi.catalogue.normalization import normalize_label, normalize_slug
from ekumidayomi.catalogue.query import CatalogueQuery as CatalogueQuery
from ekumidayomi.catalogue.types import ProductStatus
from ekumidayomi.core.types import require_utc

MAX_CATEGORY_DEPTH = 5
type Position = Annotated[int, Field(strict=True, ge=0, le=2147483647)]
type Version = Annotated[int, Field(strict=True, ge=1)]
type Slug = Annotated[str, AfterValidator(normalize_slug)]
type Name = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=120))]
type Description = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=1000))]


class Command(BaseModel):
    """Base schema for immutable category inputs with a fixed set of fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class CategoryCreate(Command):
    """Describe a new category and its initial placement and visibility."""

    slug: Slug
    name: Name
    description: Description | None = None
    parent_id: UUID | None = None
    position: Position
    is_active: StrictBool = True
    is_navigation_visible: StrictBool = True


class CategoryUpdate(Command):
    """Specify the category fields to edit and the version on which the edit is based."""

    expected_version: Version
    slug: Slug | None = None
    name: Name | None = None
    description: Description | None = None
    is_navigation_visible: StrictBool | None = None

    @model_validator(mode="after")
    def check_edits(self) -> Self:
        """Require at least one explicit edit and allow only the description to be cleared."""
        edits = self.model_fields_set - {"expected_version"}
        if not edits or any(getattr(self, key) is None for key in edits - {"description"}):
            raise ValueError("supply category edits; only description may be cleared")
        return self


class CategoryMove(Command):
    """Specify the destination parent and sibling position for a versioned move."""

    expected_version: Version
    parent_id: UUID | None
    position: Position


class SiblingVersion(Command):
    """Identify one sibling and the version the caller observed."""

    id: UUID
    expected_version: Version


class CategoryReorder(Command):
    """Supply the full sequence of versioned siblings in their requested order."""

    parent_id: UUID | None
    siblings: tuple[SiblingVersion, ...] = Field(min_length=1)


class CategoryView(CategoryCreate):
    """Represent a category and its ordered children in a navigation tree."""

    id: UUID
    version: Version
    children: tuple[CategoryView, ...] = ()

    @model_validator(mode="after")
    def check_depth(self) -> Self:
        """Reject a view whose deepest descendant exceeds the five-level limit."""
        level = self.children
        for _ in range(MAX_CATEGORY_DEPTH - 1):
            level = tuple(child for node in level for child in node.children)
        if level:
            raise ValueError("category tree exceeds five levels")
        return self


def category_views(rows: Sequence[Category]) -> tuple[CategoryView, ...]:
    """Nest rows by parent ID, preserving their input order within each sibling group."""
    siblings: dict[UUID | None, list[Category]] = defaultdict(list)
    for row in rows:
        siblings[row.parent_id].append(row)

    def build(row: Category) -> CategoryView:
        """Build one navigation node recursively from its grouped children."""
        return CategoryView(
            id=row.id,
            parent_id=row.parent_id,
            name=row.name,
            slug=row.slug,
            description=row.description,
            position=row.position,
            version=row.version,
            is_active=row.is_active,
            is_navigation_visible=row.is_navigation_visible,
            children=tuple(build(child) for child in siblings[row.id]),
        )

    return tuple(build(root) for root in siblings[None])


# Assigned ISO 3166-1 alpha-2 codes. Reserved and user-assigned codes are excluded.
_COUNTRIES = frozenset(
    """
AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS
BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE
EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM
HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC
LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA
NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW
SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO
TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW
""".split()
)


def _country(value: str) -> str:
    """Accept only assigned uppercase country identifiers."""
    if value not in _COUNTRIES:
        raise product_errors.ProductCountryError()
    return value


def _copy(value: str) -> str:
    """Preserve paragraph breaks while rejecting empty or oversized product copy."""
    value = value.strip()
    if not value or len(value) > 20000 or "\x00" in value:
        raise ValueError("invalid product description")
    return value


type Country = Annotated[str, AfterValidator(_country)]
type ProductSlug = Annotated[str, AfterValidator(lambda v: normalize_slug(v, maximum=160))]
type ProductCopy = Annotated[str, AfterValidator(_copy)]
type Text64 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=64))]
type Text70 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=70))]
type Text80 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=80))]
type Text160 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=160))]
type Text170 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=170))]
type Text180 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=180))]
type Text320 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=320))]
type Text500 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=500))]
type Text1000 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=1000))]
type Instant = Annotated[AwareDatetime, AfterValidator(require_utc)]


class ProductCategories(Command):
    """Primary category followed by the ordered secondary assignments."""

    primary: UUID | None = None
    secondary: tuple[UUID, ...] = ()

    @model_validator(mode="after")
    def check_categories(self) -> Self:
        """Require one primary and distinct category IDs."""
        if self.primary is None:
            raise product_errors.ProductPrimaryCategoryRequiredError()
        if self.primary in self.secondary or len(set(self.secondary)) != len(self.secondary):
            raise product_errors.ProductDuplicateCategoryError()
        return self

    def ordered(self) -> tuple[UUID, ...]:
        """Put the required primary category at position zero."""
        if self.primary is None:
            raise product_errors.ProductPrimaryCategoryRequiredError()
        return (self.primary, *self.secondary)


class ProductTags(Command):
    """At most 20 distinct normalized labels."""

    labels: tuple[Text64, ...] = Field(default=(), max_length=20)

    @field_validator("labels")
    @classmethod
    def unique_labels(cls, labels: tuple[str, ...]) -> tuple[str, ...]:
        """Validate case-folded storage keys and reject duplicate labels."""
        names = {label.casefold() for label in labels}
        if len(names) != len(labels) or any(len(name) > 64 for name in names):
            raise ValueError("invalid or duplicate tag")
        return labels


class ProductContent(Command):
    """Validated merchandising copy, SEO fields and editorial flags."""

    name: Text180
    short_description: Text320
    description: ProductCopy
    material: Text500 | None = None
    care_instructions: Text1000 | None = None
    fit_notes: Text500 | None = None
    size_guide_reference: Text160 | None = None
    model_measurements: Text500 | None = None
    model_wears: Text80 | None = None
    country_of_manufacture: Country | None = None
    season: Text80 | None = None
    audience: Text80 | None = None
    seo_title: Text70 | None = None
    seo_description: Text170 | None = None
    is_new: StrictBool = False
    is_limited: StrictBool = False
    is_exclusive: StrictBool = False


class ProductCreate(ProductContent):
    """Create a draft with category assignments and optional tags."""

    slug: ProductSlug
    categories: ProductCategories
    tags: ProductTags = Field(default_factory=ProductTags)


class ProductEdit(Command):
    """Patch supplied content fields at the observed product version."""

    expected_version: Version
    name: Text180 | None = None
    short_description: Text320 | None = None
    description: ProductCopy | None = None
    material: Text500 | None = None
    care_instructions: Text1000 | None = None
    fit_notes: Text500 | None = None
    size_guide_reference: Text160 | None = None
    model_measurements: Text500 | None = None
    model_wears: Text80 | None = None
    country_of_manufacture: Country | None = None
    season: Text80 | None = None
    audience: Text80 | None = None
    seo_title: Text70 | None = None
    seo_description: Text170 | None = None
    is_new: StrictBool | None = None
    is_limited: StrictBool | None = None
    is_exclusive: StrictBool | None = None

    @model_validator(mode="after")
    def check_edits(self) -> Self:
        """Require an edit and preserve non-nullable content fields."""
        edits = self.model_fields_set - {"expected_version"}
        required = {
            "name",
            "short_description",
            "description",
            "is_new",
            "is_limited",
            "is_exclusive",
        }
        if not edits or any(getattr(self, field) is None for field in edits & required):
            raise ValueError("supply valid product edits")
        return self


class ProductSchedule(Command):
    """Replace both publication bounds, using UTC and an exclusive end."""

    expected_version: Version
    starts: Instant | None
    ends: Instant | None

    @model_validator(mode="after")
    def check_window(self) -> Self:
        """Reject an empty or inverted interval."""
        if self.starts is not None and self.ends is not None and self.starts >= self.ends:
            raise product_errors.ProductWindowError()
        return self


class ProductAdminView(ProductContent):
    """Expose current content, placement, tags and lifecycle to administration."""

    id: UUID
    slug: ProductSlug
    status: ProductStatus
    version: Version
    categories: ProductCategories | None
    short_description: str
    description: str
    tags: ProductTags
    publish_starts_at: datetime | None
    publish_ends_at: datetime | None
    archived_at: datetime | None


type EditorialSummary = Annotated[
    str, AfterValidator(lambda value: normalize_label(value, maximum=300))
]


class CollectionCreate(Command):
    """Create an editorial draft with normalized copy and a unique collection slug."""

    title: Text160
    slug: Slug
    short_description: EditorialSummary | None = None
    description: ProductCopy | None = None


class CollectionUpdate(Command):
    """Patch supplied editorial fields at the observed version."""

    expected_version: Version
    title: Text160 | None = None
    slug: Slug | None = None
    short_description: EditorialSummary | None = None
    description: ProductCopy | None = None

    @model_validator(mode="after")
    def validate_edits(self) -> Self:
        """Require an edit and reserve explicit nulls for optional copy."""
        edits = self.model_fields_set - {"expected_version"}
        if not edits or any(getattr(self, key) is None for key in edits & {"title", "slug"}):
            raise ValueError("supply valid editorial fields")
        return self


class CollectionWindow(Command):
    """Replace both bounds of an optional UTC visibility window."""

    starts_at: Instant | None = None
    ends_at: Instant | None = None

    @model_validator(mode="after")
    def validate_order(self) -> Self:
        """Reject an empty or inverted interval."""
        if (
            self.starts_at is not None
            and self.ends_at is not None
            and self.starts_at >= self.ends_at
        ):
            raise CollectionWindowError()
        return self


class CollectionSchedule(CollectionWindow):
    """Set a versioned collection publication window."""

    expected_version: Version


class CollectionMembershipInput(CollectionSchedule):
    """Place one product at a free position, optionally for a limited time."""

    product_id: UUID
    position: Position


class CollectionReorder(Command):
    """Supply every current membership ID in its desired order."""

    expected_version: Version
    member_ids: tuple[UUID, ...]

    @field_validator("member_ids")
    @classmethod
    def unique_members(cls, ids: tuple[UUID, ...]) -> tuple[UUID, ...]:
        """Reject repeated membership IDs."""
        if len(ids) != len(set(ids)):
            raise CollectionOrderError()
        return ids


class FeaturedCollectionVersion(Command):
    """Identify one featured collection and its observed version."""

    id: UUID
    expected_version: Version


class HomepagePlacement(Command):
    """Assign one collection a homepage slot or clear its slot."""

    expected_version: Version
    position: Position | None


class CollectionSummary(Command):
    """Public editorial information for collection lists."""

    model_config = ConfigDict(from_attributes=True, extra="ignore", frozen=True)
    id: UUID
    slug: Slug
    title: Text160
    short_description: EditorialSummary | None
    homepage_position: Position | None


class CollectionView(CollectionSummary):
    """Editorial detail with public product IDs in merchandising order."""

    description: ProductCopy | None
    product_ids: tuple[UUID, ...]


type Sku = Annotated[str, AfterValidator(rules.normalize_sku)]
type Text100 = Annotated[str, AfterValidator(lambda v: normalize_label(v, maximum=100))]
type Swatch = Annotated[str | None, AfterValidator(rules.normalize_swatch)]


class OptionWrite(Command):
    """Create or rename an ordered option on a versioned product."""

    expected_version: Version
    name: Text80


class OptionValueWrite(Command):
    """Create or replace a value's label and optional colour swatch."""

    expected_version: Version
    value: Text100
    swatch_hex: Swatch = None


class OptionSelectionInput(Command):
    """Identify a selected value within its option."""

    option_id: UUID
    value_id: UUID


class VariantCreate(Command):
    """Create a sellable configuration with a server-computed combination key."""

    expected_version: Version
    sku: Sku
    selections: tuple[OptionSelectionInput, ...] = Field(default=(), max_length=4)
    name: Text160 | None = None
    is_active: StrictBool = True


class VariantEdit(Command):
    """Identify the product and variant versions observed by the admin."""

    expected_version: Version
    variant_version: Version


class VariantRename(VariantEdit):
    """Replace or clear the variant-specific display name."""

    name: Text160 | None


class VariantActivation(VariantEdit):
    """Set variant availability for new catalogue selections."""

    is_active: StrictBool


class VariantSkuChange(VariantEdit):
    """Request an audited change of the normalized SKU."""

    sku: Sku


class VariantMatrixInput(Command):
    """Generate the missing combinations using deterministic candidate SKUs."""

    expected_version: Version
    sku_prefix: Text64


class CatalogueOrder(Command):
    """Supply all IDs in one sibling set in the requested display order."""

    expected_version: Version
    ids: tuple[UUID, ...]


class OptionValueView(Command):
    """Display one ordered choice and its optional swatch."""

    id: UUID
    value: str
    swatch_hex: str | None


class OptionView(Command):
    """Group ordered values under their option."""

    id: UUID
    name: str
    values: tuple[OptionValueView, ...]


class VariantView(Command):
    """Expose variant identity and ordered selections for catalogue screens."""

    id: UUID
    name: str | None
    selections: tuple[OptionSelectionInput, ...]


class AdminVariantView(VariantView):
    """Add SKU, activation and concurrency data for admin edits."""

    sku: str
    version: Version
    is_active: bool


class CategoryBreadcrumb(Command):
    """Expose a category's public identity in a navigation trail."""

    slug: str
    name: str


class CategoryNode(CategoryBreadcrumb):
    """Describe a visible navigation node and its root-to-self trail."""

    breadcrumbs: tuple[CategoryBreadcrumb, ...]
    children: tuple[CategoryNode, ...]


class UnavailableCommerceProjection(Command):
    """Distinguish an unavailable commerce domain from a zero-valued result."""

    available: Literal[False] = False
    reason: Literal["pricing_pending", "inventory_pending", "ratings_pending"]


class ProductSummary(Command):
    """Expose the product identity and copy needed for a product card."""

    id: UUID
    slug: str
    name: str
    short_description: str
    media: tuple[()] = ()
    price: UnavailableCommerceProjection = UnavailableCommerceProjection(reason="pricing_pending")
    availability: UnavailableCommerceProjection = UnavailableCommerceProjection(
        reason="inventory_pending"
    )
    rating: UnavailableCommerceProjection = UnavailableCommerceProjection(reason="ratings_pending")


class ProductDetail(ProductSummary):
    """Extend a public card with copy and selectable configurations."""

    description: str
    material: str | None
    care_instructions: str | None
    fit_notes: str | None
    options: tuple[OptionView, ...]
    variants: tuple[VariantView, ...]


class CataloguePage[T](Command):
    """Return an ordered page and its total before pagination."""

    items: tuple[T, ...]
    page: int
    page_size: int
    total: int


class CanonicalProduct(Command):
    """Carry the destination for a historical product slug."""

    slug: ProductSlug


class ObservedVersion(Command):
    """Identify the version the editor saw."""

    expected_version: Version


class CategoryActivation(ObservedVersion):
    """Change a category's active flag."""

    is_active: StrictBool


class SlugChange(ObservedVersion):
    """Reserve a new canonical product slug."""

    slug: ProductSlug


class CategoryAssignment(ObservedVersion):
    """Replace the complete set of assigned categories."""

    categories: ProductCategories


class TagAssignment(ObservedVersion):
    """Replace the complete set of normalized tags."""

    tags: ProductTags


class HomepageOrder(Command):
    """Order the current featured collections with their observed versions."""

    placements: tuple[FeaturedCollectionVersion, ...]


class DuplicateProduct(ObservedVersion):
    """Select the merchandising data to copy into a fresh draft."""

    name: Text180
    slug: ProductSlug
    copy_categories: StrictBool = False
    copy_tags: StrictBool = False
    copy_content: StrictBool = False
    copy_options: StrictBool = False


class ResourceId(Command):
    """Identify the affected resource."""

    id: UUID


class PublishedResource(ResourceId):
    """Return the version that passed every publication requirement."""

    version: Version
    missing: tuple[str, ...]


class ProductPreview(Command):
    """Pair storefront-shaped content with the private lifecycle state."""

    product: ProductDetail
    status: ProductStatus
    version: Version
    publish_starts_at: datetime | None
    publish_ends_at: datetime | None


class AdminSearch(Command):
    """Filter a bounded private page by exact resource identifiers."""

    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=24, ge=1, le=100)
    id: UUID | None = None
    slug: ProductSlug | None = None


class AdminProductSearch(AdminSearch):
    """Allow exact, normalized SKU lookup on the product list."""

    sku: Sku | None = None


class AdminRow(ResourceId):
    """Expose list identity and the current optimistic edit token."""

    name: str
    slug: str
    version: Version
    state: str


class ProductEditor(Command):
    """Load editable merchandising data, choices and all variants."""

    product: ProductAdminView
    options: tuple[OptionView, ...]
    variants: tuple[AdminVariantView, ...]


class AdminMember(Command):
    """Identify an editable membership and its visibility window."""

    id: UUID
    product_id: UUID
    position: Position
    visible_starts_at: datetime | None
    visible_ends_at: datetime | None


class CollectionEditor(CollectionSummary):
    """Load editorial fields, lifecycle and all ordered memberships."""

    description: str | None
    status: str
    version: Version
    publish_starts_at: datetime | None
    publish_ends_at: datetime | None
    members: tuple[AdminMember, ...]
