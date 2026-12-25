"""Named mutation evidence; category copy stays outside the audit log."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import ClassVar
from uuid import UUID

from ekumidayomi.audit.events import BaseAuditEvent


class CategoryEvent(BaseAuditEvent):
    """Identify a category as the target of an administrative audit event."""

    target_type: ClassVar[str] = "catalogue_category"

    @property
    def metadata(self) -> Mapping[str, object]:
        """Return empty metadata for actions fully described by the event and target."""
        return {}


class CategoryCreatedEvent(CategoryEvent):
    """Record creation of a catalogue category."""

    action = "catalogue.category_created"


@dataclass(frozen=True, kw_only=True)
class CategoryUpdatedEvent(CategoryEvent):
    """Identify the category fields affected by an edit."""

    action: ClassVar[str] = "catalogue.category_updated"
    allowed_metadata_keys: ClassVar = frozenset({"changed_fields"})
    changed_fields: tuple[str, ...]

    @property
    def metadata(self) -> Mapping[str, object]:
        """Return the names of the changed fields, keeping their values private."""
        return {"changed_fields": self.changed_fields}


@dataclass(frozen=True, kw_only=True)
class CategoryMovedEvent(CategoryEvent):
    """Record both placements of a category when its subtree moves."""

    action: ClassVar[str] = "catalogue.category_moved"
    allowed_metadata_keys: ClassVar = frozenset(
        {"old_parent", "new_parent", "old_position", "new_position"}
    )
    old_parent: UUID | None
    new_parent: UUID | None
    old_position: int
    new_position: int

    @property
    def metadata(self) -> Mapping[str, object]:
        """Return the parent IDs and sibling positions before and after the move."""
        return {
            "old_parent": self.old_parent,
            "new_parent": self.new_parent,
            "old_position": self.old_position,
            "new_position": self.new_position,
        }


class CategoryReorderedEvent(CategoryEvent):
    """Record a category whose position changed during a sibling reorder."""

    action = "catalogue.category_reordered"


class CategoryActivatedEvent(CategoryEvent):
    """Record the transition of a category to active status."""

    action = "catalogue.category_activated"


class CategoryDeactivatedEvent(CategoryEvent):
    """Record the transition of a category to inactive status."""

    action = "catalogue.category_deactivated"


class ProductEvent(BaseAuditEvent):
    """Audit a product mutation using its durable ID."""

    target_type: ClassVar[str] = "catalogue_product"

    @property
    def metadata(self) -> Mapping[str, object]:
        """Keep merchandising copy and raw tags out of the audit log."""
        return {}


class ProductCreatedEvent(ProductEvent):
    """Record the product created action."""

    action = "catalogue.product_created"


class ProductUpdatedEvent(ProductEvent):
    """Record the product updated action."""

    action = "catalogue.product_updated"


class ProductCategorizedEvent(ProductEvent):
    """Record the product categorized action."""

    action = "catalogue.product_categorized"


class ProductTaggedEvent(ProductEvent):
    """Record the product tagged action."""

    action = "catalogue.product_tagged"


class ProductSlugChangedEvent(ProductEvent):
    """Record the product slug changed action."""

    action = "catalogue.product_slug_changed"


class ProductScheduledEvent(ProductEvent):
    """Record the product scheduled action."""

    action = "catalogue.product_scheduled"


class ProductPublishedEvent(ProductEvent):
    """Record the product published action."""

    action = "catalogue.product_published"


class ProductUnpublishedEvent(ProductEvent):
    """Record the product unpublished action."""

    action = "catalogue.product_unpublished"


class ProductArchivedEvent(ProductEvent):
    """Record the product archived action."""

    action = "catalogue.product_archived"


class CollectionEvent(BaseAuditEvent):
    """Record an admin action against a collection."""

    target_type: ClassVar[str] = "catalogue_collection"

    @property
    def metadata(self) -> Mapping[str, object]:
        """Use the event action and target ID for collection-wide mutations."""
        return {}


@dataclass(frozen=True, kw_only=True)
class CollectionMemberEvent(CollectionEvent):
    """Identify the product affected by a membership mutation."""

    product_id: UUID
    allowed_metadata_keys: ClassVar = frozenset({"product_id"})

    @property
    def metadata(self) -> Mapping[str, object]:
        """Expose only the stable product ID."""
        return {"product_id": str(self.product_id)}


class CollectionCreatedEvent(CollectionEvent):
    """Audit the created collection action."""

    action = "catalogue.collection_created"


class CollectionUpdatedEvent(CollectionEvent):
    """Audit the updated collection action."""

    action = "catalogue.collection_updated"


class CollectionScheduledEvent(CollectionEvent):
    """Audit the scheduled collection action."""

    action = "catalogue.collection_scheduled"


class CollectionPublishedEvent(CollectionEvent):
    """Audit the published collection action."""

    action = "catalogue.collection_published"


class CollectionUnpublishedEvent(CollectionEvent):
    """Audit the unpublished collection action."""

    action = "catalogue.collection_unpublished"


class CollectionArchivedEvent(CollectionEvent):
    """Audit the archived collection action."""

    action = "catalogue.collection_archived"


class CollectionHomepageReorderedEvent(CollectionEvent):
    """Audit the homepage reordered collection action."""

    action = "catalogue.collection_homepage_reordered"


class CollectionProductAddedEvent(CollectionMemberEvent):
    """Audit the product added collection action."""

    action = "catalogue.collection_product_added"


class CollectionProductRemovedEvent(CollectionMemberEvent):
    """Audit the product removed collection action."""

    action = "catalogue.collection_product_removed"


class CollectionMemberScheduledEvent(CollectionMemberEvent):
    """Audit the member scheduled collection action."""

    action = "catalogue.collection_member_scheduled"


class CollectionProductsReorderedEvent(CollectionEvent):
    """Audit the products reordered collection action."""

    action = "catalogue.collection_products_reordered"
