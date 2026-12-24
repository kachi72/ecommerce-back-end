"""Admin category mutations own the transaction and its audit evidence."""

from dataclasses import dataclass
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError

from ekumidayomi.audit.model import ActorKind
from ekumidayomi.audit.service import AuditActor, record_event
from ekumidayomi.auth.permissions import Permission, authorize
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import errors as pe
from ekumidayomi.catalogue import events
from ekumidayomi.catalogue import repository as repo
from ekumidayomi.catalogue import schemas as ps
from ekumidayomi.catalogue.errors import (
    CategoryDepthExceededError,
    CategoryHierarchyError,
    CategoryNotFoundError,
    CategorySlugConflictError,
    CategoryVersionConflictError,
)
from ekumidayomi.catalogue.model import Category, Product, ProductSlugAlias
from ekumidayomi.catalogue.normalization import normalize_slug
from ekumidayomi.catalogue.schemas import (
    MAX_CATEGORY_DEPTH,
    CategoryCreate,
    CategoryMove,
    CategoryReorder,
    CategoryUpdate,
    Version,
)
from ekumidayomi.catalogue.types import ProductStatus
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import UnitOfWork


async def _begin(uow: UnitOfWork, actor: Actor) -> AuditActor:
    """Authorize the admin, lock the category tree and identify the audit actor."""
    await authorize(uow, actor, Permission.CATALOGUE_MANAGE, lock=True)
    await repo.lock_category_tree(uow)
    return AuditActor(ActorKind.ADMINISTRATOR, actor.user_id)


async def _category(uow: UnitOfWork, category_id: UUID) -> Category:
    """Load and lock the mutation target, raising CategoryNotFoundError if absent."""
    row = await repo.find_category(uow, category_id, lock=True)
    if row is None:
        raise CategoryNotFoundError()
    return row


def _check_version(row: Category, expected: int) -> None:
    """Reject a write unless the caller supplies the current integer version."""
    if type(expected) is not int or row.version != expected:
        raise CategoryVersionConflictError()


async def _validate_placement(
    uow: UnitOfWork, parent_id: UUID | None, moving: Category | None = None
) -> None:
    """Verify the parent exists and the entire subtree fits without creating a cycle."""
    if parent_id is None:
        return
    await _category(uow, parent_id)
    ancestors = await repo.category_ancestors(uow, parent_id)
    height = 1
    if moving is not None:
        if moving.id == parent_id or any(row.id == moving.id for row in ancestors):
            raise CategoryHierarchyError()
        height = await repo.subtree_height(uow, moving.id)
    if 1 + len(ancestors) + height > MAX_CATEGORY_DEPTH:
        raise CategoryDepthExceededError()


async def _commit(uow: UnitOfWork) -> None:
    """Commit the mutation and audit records, translating known uniqueness conflicts."""
    try:
        await uow.commit()
    except IntegrityError as exc:
        await uow.rollback()
        # asyncpg wraps PostgreSQL's constraint_name on the driver's original cause.
        driver_error = exc.orig.__cause__ if exc.orig else None
        name = getattr(driver_error, "constraint_name", None)
        if name == "uq_catalogue_categories_slug":
            raise CategorySlugConflictError() from exc
        if name == "uq_catalogue_categories_parent_id_position":
            raise CategoryHierarchyError() from exc
        raise


async def create_category(
    uow: UnitOfWork, actor: Actor, data: CategoryCreate, *, correlation_id: str
) -> Category:
    """Create an admin-authorized category and commit its creation audit event."""
    audit_actor = await _begin(uow, actor)
    await _validate_placement(uow, data.parent_id)
    row = Category(id=uuid4(), **data.model_dump())
    uow.session.add(row)
    record_event(
        uow,
        events.CategoryCreatedEvent(
            actor=audit_actor, target_id=row.id, correlation_id=correlation_id
        ),
    )
    await _commit(uow)
    return row


async def update_category(
    uow: UnitOfWork, actor: Actor, category_id: UUID, data: CategoryUpdate, *, correlation_id: str
) -> Category:
    """Apply a versioned edit and audit the names of fields whose values changed."""
    audit_actor = await _begin(uow, actor)
    row = await _category(uow, category_id)
    _check_version(row, data.expected_version)
    edits = data.model_dump(exclude_unset=True, exclude={"expected_version"})
    changed = tuple(sorted(key for key, value in edits.items() if getattr(row, key) != value))
    if changed:
        for key in changed:
            setattr(row, key, edits[key])
        row.version += 1
        record_event(
            uow,
            events.CategoryUpdatedEvent(
                actor=audit_actor,
                target_id=row.id,
                correlation_id=correlation_id,
                changed_fields=changed,
            ),
        )
    await _commit(uow)
    return row


async def move_category(
    uow: UnitOfWork, actor: Actor, category_id: UUID, data: CategoryMove, *, correlation_id: str
) -> Category:
    """Move a versioned subtree to a free sibling position and audit the placement change."""
    audit_actor = await _begin(uow, actor)
    row = await _category(uow, category_id)
    _check_version(row, data.expected_version)
    if (row.parent_id, row.position) != (data.parent_id, data.position):
        await _validate_placement(uow, data.parent_id, row)
        record_event(
            uow,
            events.CategoryMovedEvent(
                actor=audit_actor,
                target_id=row.id,
                correlation_id=correlation_id,
                old_parent=row.parent_id,
                new_parent=data.parent_id,
                old_position=row.position,
                new_position=data.position,
            ),
        )
        row.parent_id, row.position = data.parent_id, data.position
        row.version += 1
    await _commit(uow)
    return row


async def reorder_categories(
    uow: UnitOfWork, actor: Actor, data: CategoryReorder, *, correlation_id: str
) -> None:
    """Reorder a complete set of versioned siblings and audit each changed position."""
    audit_actor = await _begin(uow, actor)
    if data.parent_id is not None:
        await _category(uow, data.parent_id)
    rows = {row.id: row for row in await repo.list_category_children(uow, data.parent_id)}
    if len(rows) != len(data.siblings) or rows.keys() != {entry.id for entry in data.siblings}:
        raise CategoryHierarchyError()
    for entry in data.siblings:
        _check_version(rows[entry.id], entry.expected_version)
    for position, entry in enumerate(data.siblings):
        row = rows[entry.id]
        if row.position != position:
            row.position = position
            row.version += 1
            record_event(
                uow,
                events.CategoryReorderedEvent(
                    actor=audit_actor, target_id=row.id, correlation_id=correlation_id
                ),
            )
    await _commit(uow)


async def set_category_active(
    uow: UnitOfWork,
    actor: Actor,
    category_id: UUID,
    *,
    is_active: bool,
    expected_version: Version,
    correlation_id: str,
) -> Category:
    """Set the versioned category's active flag and audit any transition."""
    audit_actor = await _begin(uow, actor)
    row = await _category(uow, category_id)
    _check_version(row, expected_version)
    if type(is_active) is not bool:
        raise CategoryHierarchyError()
    if row.is_active != is_active:
        row.is_active = is_active
        row.version += 1
        event = events.CategoryActivatedEvent if is_active else events.CategoryDeactivatedEvent
        record_event(uow, event(actor=audit_actor, target_id=row.id, correlation_id=correlation_id))
    await _commit(uow)
    return row


@dataclass(frozen=True)
class PublicationReadiness:
    """Sorted, safe identifiers of requirements blocking publication."""

    missing: tuple[str, ...]


def assess_publication(
    *,
    name: str,
    short_description: str,
    description: str,
    primary_active: bool,
    require_variant: bool = False,
    active_variant: bool = False,
    require_media: bool = False,
    primary_image: bool = False,
) -> PublicationReadiness:
    """Evaluate content and category readiness plus enabled downstream requirements."""
    satisfied = {
        "name": bool(name.strip()),
        "short_description": bool(short_description.strip()),
        "description": bool(description.strip()),
        "primary_category": primary_active,
        "variant": not require_variant or active_variant,
        "image": not require_media or primary_image,
    }
    return PublicationReadiness(tuple(sorted(key for key, valid in satisfied.items() if not valid)))


async def _editable(
    uow: UnitOfWork, actor: Actor, product_id: UUID, version: int
) -> tuple[AuditActor, Product]:
    """Authorize, serialize with category writers and reject archived or stale edits."""
    audit_actor = await _begin(uow, actor)
    product = await repo.find_product(uow, product_id, lock=True)
    if product is None:
        raise pe.ProductNotFoundError()
    if product.archived_at is not None:
        raise pe.ProductArchivedError()
    if type(version) is not int or product.version != version:
        raise pe.ProductVersionConflictError()
    return audit_actor, product


async def _reserve_slug(uow: UnitOfWork, slug: str) -> None:
    """Check both slug namespaces while holding their shared reservation lock."""
    await repo.lock_product_slugs(uow)
    if await repo.resolve_product_slug(uow, slug) is not None:
        raise pe.ProductSlugConflictError()


async def _assign_categories(uow: UnitOfWork, product_id: UUID, data: ps.ProductCategories) -> None:
    """Require reachable active categories before replacing the ordered links."""
    ids = data.ordered()
    active = repo.active_category_ids()
    found = (await uow.session.scalars(sa.select(active.c.id).where(active.c.id.in_(ids)))).all()
    if set(found) != set(ids):
        raise pe.ProductCategoryInactiveError()
    await repo.replace_categories(uow, product_id, ids)


async def _finish_product(
    uow: UnitOfWork,
    row: Product,
    actor: AuditActor,
    event: type[events.ProductEvent],
    correlation_id: str,
) -> Product:
    """Advance the version and commit the mutation together with its audit record."""
    row.version += 1
    record_event(uow, event(actor=actor, target_id=row.id, correlation_id=correlation_id))
    await uow.commit()
    return row


async def create_product(
    uow: UnitOfWork, actor: Actor, data: ps.ProductCreate, *, correlation_id: str
) -> Product:
    """Create a draft, its primary assignment and its tags in one transaction."""
    audit_actor = await _begin(uow, actor)
    await _reserve_slug(uow, data.slug)
    row = Product(id=uuid4(), **data.model_dump(exclude={"categories", "tags"}))
    uow.session.add(row)
    await uow.session.flush()
    await _assign_categories(uow, row.id, data.categories)
    await repo.replace_tags(uow, row.id, data.tags.labels)
    record_event(
        uow,
        events.ProductCreatedEvent(
            actor=audit_actor, target_id=row.id, correlation_id=correlation_id
        ),
    )
    await uow.commit()
    return row


async def edit_product(
    uow: UnitOfWork, actor: Actor, product_id: UUID, data: ps.ProductEdit, *, correlation_id: str
) -> Product:
    """Patch the supplied merchandising fields while preserving omitted values."""
    audit_actor, row = await _editable(uow, actor, product_id, data.expected_version)
    for key, value in data.model_dump(exclude_unset=True, exclude={"expected_version"}).items():
        setattr(row, key, value)
    return await _finish_product(uow, row, audit_actor, events.ProductUpdatedEvent, correlation_id)


async def change_product_slug(
    uow: UnitOfWork,
    actor: Actor,
    product_id: UUID,
    expected_version: int,
    slug: str,
    *,
    correlation_id: str,
) -> Product:
    """Reserve the new canonical slug and preserve the old one for redirects."""
    audit_actor, row = await _editable(uow, actor, product_id, expected_version)
    slug = normalize_slug(slug, maximum=160)
    if slug == row.slug:
        await uow.commit()
        return row
    await _reserve_slug(uow, slug)
    uow.session.add(ProductSlugAlias(product_id=row.id, slug=row.slug))
    row.slug = slug
    return await _finish_product(
        uow, row, audit_actor, events.ProductSlugChangedEvent, correlation_id
    )


async def categorize_product(
    uow: UnitOfWork,
    actor: Actor,
    product_id: UUID,
    expected_version: int,
    data: ps.ProductCategories,
    *,
    correlation_id: str,
) -> Product:
    """Replace the primary and secondary assignments atomically."""
    audit_actor, row = await _editable(uow, actor, product_id, expected_version)
    await _assign_categories(uow, row.id, data)
    return await _finish_product(
        uow, row, audit_actor, events.ProductCategorizedEvent, correlation_id
    )


async def tag_product(
    uow: UnitOfWork,
    actor: Actor,
    product_id: UUID,
    expected_version: int,
    data: ps.ProductTags,
    *,
    correlation_id: str,
) -> Product:
    """Replace the product's normalized tag membership."""
    audit_actor, row = await _editable(uow, actor, product_id, expected_version)
    await repo.replace_tags(uow, row.id, data.labels)
    return await _finish_product(uow, row, audit_actor, events.ProductTaggedEvent, correlation_id)


async def schedule_product(
    uow: UnitOfWork,
    actor: Actor,
    product_id: UUID,
    data: ps.ProductSchedule,
    *,
    correlation_id: str,
) -> Product:
    """Replace the visibility window without publishing a draft."""
    audit_actor, row = await _editable(uow, actor, product_id, data.expected_version)
    row.publish_starts_at, row.publish_ends_at = data.starts, data.ends
    return await _finish_product(
        uow, row, audit_actor, events.ProductScheduledEvent, correlation_id
    )


async def publish_product(
    uow: UnitOfWork, actor: Actor, product_id: UUID, expected_version: int, *, correlation_id: str
) -> Product:
    """Publish a ready draft subject to its configured visibility window."""
    audit_actor, row = await _editable(uow, actor, product_id, expected_version)
    if row.status != ProductStatus.DRAFT:
        raise pe.ProductTransitionError()
    primary_active = await uow.session.scalar(
        sa.select(repo.primary_is_active()).select_from(Product).where(Product.id == row.id)
    )
    readiness = assess_publication(
        name=row.name,
        short_description=row.short_description,
        description=row.description,
        primary_active=bool(primary_active),
    )
    if readiness.missing:
        raise pe.ProductNotReadyError(readiness.missing)
    row.status = ProductStatus.PUBLISHED.value
    return await _finish_product(
        uow, row, audit_actor, events.ProductPublishedEvent, correlation_id
    )


async def unpublish_product(
    uow: UnitOfWork, actor: Actor, product_id: UUID, expected_version: int, *, correlation_id: str
) -> Product:
    """Return a published product to draft and clear its publication window."""
    audit_actor, row = await _editable(uow, actor, product_id, expected_version)
    if row.status != ProductStatus.PUBLISHED:
        raise pe.ProductTransitionError()
    row.status = ProductStatus.DRAFT.value
    row.publish_starts_at = row.publish_ends_at = None
    return await _finish_product(
        uow, row, audit_actor, events.ProductUnpublishedEvent, correlation_id
    )


async def archive_product(
    uow: UnitOfWork, actor: Actor, product_id: UUID, expected_version: int, *, correlation_id: str
) -> Product:
    """Withdraw the product permanently while retaining its ID, aliases and associations."""
    audit_actor, row = await _editable(uow, actor, product_id, expected_version)
    row.status = ProductStatus.ARCHIVED.value
    row.archived_at = utc_now()
    row.publish_starts_at = row.publish_ends_at = None
    return await _finish_product(uow, row, audit_actor, events.ProductArchivedEvent, correlation_id)
