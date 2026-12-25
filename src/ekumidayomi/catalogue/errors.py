"""Public failures for category operations."""

from ekumidayomi.core.errors import ConflictError, NotFoundError, ValidationError


class CategoryNotFoundError(NotFoundError):
    """A category referenced by the operation could not be found."""

    code = "catalogue_category_not_found"
    message = "Category was not found."


class CategorySlugConflictError(ConflictError):
    """Another category already uses the normalized slug."""

    code = "catalogue_category_slug_conflict"
    message = "Category slug is already in use."


class CategoryHierarchyError(ValidationError):
    """The requested operation violates category hierarchy or ordering rules."""

    code = "catalogue_category_hierarchy_invalid"
    message = "Category placement or sibling order is invalid."


class CategoryDepthExceededError(ValidationError):
    """Placing the subtree here would exceed the catalogue depth limit."""

    code = "catalogue_category_depth_exceeded"
    message = "Category hierarchy exceeds the maximum depth."


class CategoryVersionConflictError(ConflictError):
    """The supplied version is stale or invalid for this category."""

    code = "catalogue_category_version_conflict"
    message = "Category has changed. Reload before editing."


class CategoryHasChildrenError(ConflictError):
    """Child categories must be moved before their parent can be deleted."""

    code = "catalogue_category_has_children"
    message = "Category still has children."


class ProductNotFoundError(NotFoundError):
    """Product was not found."""

    code = "catalogue_product_not_found"
    message = "Product was not found."


class ProductSlugConflictError(ConflictError):
    """Product slug is already reserved."""

    code = "catalogue_product_slug_conflict"
    message = "Product slug is already reserved."


class ProductWindowError(ValidationError):
    """Publication end must follow its start."""

    code = "catalogue_product_window"
    message = "Publication end must follow its start."


class ProductTransitionError(ConflictError):
    """This publication transition is unavailable."""

    code = "catalogue_product_transition"
    message = "This publication transition is unavailable."


class ProductVersionConflictError(ConflictError):
    """Product has changed. Reload before editing."""

    code = "catalogue_product_version_conflict"
    message = "Product has changed. Reload before editing."


class ProductCategoryInactiveError(ValidationError):
    """The selected category or an ancestor is inactive."""

    code = "catalogue_product_category_inactive"
    message = "The selected category or an ancestor is inactive."


class ProductPrimaryCategoryRequiredError(ValidationError):
    """A primary category is required."""

    code = "catalogue_product_primary_category_required"
    message = "A primary category is required."


class ProductDuplicateCategoryError(ValidationError):
    """Each category may be assigned only once."""

    code = "catalogue_product_duplicate_category"
    message = "Each category may be assigned only once."


class ProductCountryError(ValidationError):
    """Use an assigned uppercase two-letter country code."""

    code = "catalogue_product_country"
    message = "Use an assigned uppercase two-letter country code."


class ProductArchivedError(ConflictError):
    """Archived products cannot be edited."""

    code = "catalogue_product_archived"
    message = "Archived products cannot be edited."


class ProductNotReadyError(ValidationError):
    """Expose only known publication requirements in the public error details."""

    code = "catalogue_product_not_ready"
    message = "Product is not ready for publication."

    def __init__(self, missing: tuple[str, ...]) -> None:
        """Return unique, sorted requirement identifiers."""
        allowed = {
            "name",
            "short_description",
            "description",
            "primary_category",
            "variant",
            "image",
        }
        if not missing or not set(missing) <= allowed:
            raise ValueError("invalid publication requirements")
        super().__init__(details={"missing": tuple(sorted(set(missing)))})


class CollectionNotFoundError(NotFoundError):
    """Collection was not found."""

    code = "catalogue_collection_not_found"
    message = "Collection was not found."


class CollectionSlugConflictError(ConflictError):
    """Collection slug is already in use."""

    code = "catalogue_collection_slug_conflict"
    message = "Collection slug is already in use."


class CollectionWindowError(ValidationError):
    """The end of a visibility window must follow its start."""

    code = "catalogue_collection_window"
    message = "The end of a visibility window must follow its start."


class CollectionTransitionError(ConflictError):
    """This collection transition is unavailable."""

    code = "catalogue_collection_transition"
    message = "This collection transition is unavailable."


class CollectionDuplicateMemberError(ConflictError):
    """Product is already in this collection."""

    code = "catalogue_collection_duplicate_member"
    message = "Product is already in this collection."


class CollectionOrderError(ValidationError):
    """The requested placement or order is invalid."""

    code = "catalogue_collection_order"
    message = "The requested placement or order is invalid."


class CollectionNotReadyError(ConflictError):
    """Publication requires a currently visible product."""

    code = "catalogue_collection_not_ready"
    message = "Publication requires a currently visible product."


class CollectionVersionConflictError(ConflictError):
    """Collection has changed. Reload before editing."""

    code = "catalogue_collection_version_conflict"
    message = "Collection has changed. Reload before editing."


class CollectionMemberNotFoundError(NotFoundError):
    """Product membership was not found."""

    code = "catalogue_collection_member_not_found"
    message = "Product membership was not found."
