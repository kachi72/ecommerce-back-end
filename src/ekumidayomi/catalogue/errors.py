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
