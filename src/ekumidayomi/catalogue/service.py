"""Admin category mutations own the transaction and its audit evidence."""

from collections.abc import Sequence
from dataclasses import dataclass
from hashlib import sha256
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
from ekumidayomi.catalogue import variants as rules
from ekumidayomi.catalogue.cache import bump
from ekumidayomi.catalogue.errors import (
    CategoryDepthExceededError,
    CategoryHierarchyError,
    CategoryNotFoundError,
    CategorySlugConflictError,
    CategoryVersionConflictError,
)
from ekumidayomi.catalogue.model import (
    Category,
    Collection,
    CollectionProduct,
    Product,
    ProductOption,
    ProductOptionValue,
    ProductSlugAlias,
    ProductVariant,
    VariantOptionValue,
)
from ekumidayomi.catalogue.normalization import normalize_slug
from ekumidayomi.catalogue.ports import VariantReferenceChecker
from ekumidayomi.catalogue.schemas import (
    MAX_CATEGORY_DEPTH,
    CategoryCreate,
    CategoryMove,
    CategoryReorder,
    CategoryUpdate,
    Version,
)
from ekumidayomi.catalogue.types import CollectionStatus, ProductStatus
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
    await bump(uow, "taxonomy")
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
        await bump(uow, "taxonomy")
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
        await bump(uow, "taxonomy")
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
    moved = False
    for position, entry in enumerate(data.siblings):
        row = rows[entry.id]
        if row.position != position:
            row.position = position
            moved = True
            row.version += 1
            record_event(
                uow,
                events.CategoryReorderedEvent(
                    actor=audit_actor, target_id=row.id, correlation_id=correlation_id
                ),
            )
    if moved:
        await bump(uow, "taxonomy")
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
        await bump(uow, "taxonomy")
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
    await bump(uow, "products")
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
    await bump(uow, "products")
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
    active_variant = await uow.session.scalar(
        sa.select(repo.active_variant_exists()).select_from(Product).where(Product.id == row.id)
    )
    readiness = assess_publication(
        name=row.name,
        short_description=row.short_description,
        description=row.description,
        primary_active=bool(primary_active),
        require_variant=True,
        active_variant=bool(active_variant),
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


async def _collection_actor(uow: UnitOfWork, actor: Actor) -> AuditActor:
    """Authorize the admin and serialize catalogue collection writers."""
    await authorize(uow, actor, Permission.CATALOGUE_MANAGE, lock=True)
    await repo.lock_collections(uow)
    return AuditActor(ActorKind.ADMINISTRATOR, actor.user_id)


async def _collection_write(
    uow: UnitOfWork, actor: Actor, key: UUID, version: int
) -> tuple[AuditActor, Collection]:
    """Load an editable collection under lock and verify the caller's version."""
    admin = await _collection_actor(uow, actor)
    row = await repo.find_collection(uow, key, lock=True)
    if row is None:
        raise pe.CollectionNotFoundError()
    if type(version) is not int or version != row.version:
        raise pe.CollectionVersionConflictError()
    if row.status == CollectionStatus.ARCHIVED:
        raise pe.CollectionTransitionError()
    return admin, row


async def _check_collection_slug(uow: UnitOfWork, slug: str, key: UUID) -> None:
    """Reserve a collection slug while holding the collection writer lock."""
    used = await uow.session.scalar(
        sa.select(Collection.id).where(Collection.slug == slug, Collection.id != key)
    )
    if used is not None:
        raise pe.CollectionSlugConflictError()


async def _finish_collection(
    uow: UnitOfWork, row: Collection, event: events.CollectionEvent
) -> Collection:
    """Increment the aggregate version and commit the mutation with its audit record."""
    row.version += 1
    record_event(uow, event)
    await bump(uow, "collections")
    await uow.commit()
    return row


async def create_collection(
    uow: UnitOfWork, actor: Actor, data: ps.CollectionCreate, *, correlation_id: str
) -> Collection:
    """Create a version-one editorial draft."""
    admin = await _collection_actor(uow, actor)
    key = uuid4()
    await _check_collection_slug(uow, data.slug, key)
    row = Collection(id=key, **data.model_dump())
    uow.session.add(row)
    record_event(
        uow,
        events.CollectionCreatedEvent(actor=admin, target_id=key, correlation_id=correlation_id),
    )
    await bump(uow, "collections")
    await uow.commit()
    return row


async def update_collection(
    uow: UnitOfWork, actor: Actor, key: UUID, data: ps.CollectionUpdate, *, correlation_id: str
) -> Collection:
    """Apply supplied editorial changes and retain omitted fields."""
    admin, row = await _collection_write(uow, actor, key, data.expected_version)
    if data.slug is not None:
        await _check_collection_slug(uow, data.slug, key)
    for field, value in data.model_dump(exclude_unset=True, exclude={"expected_version"}).items():
        setattr(row, field, value)
    return await _finish_collection(
        uow,
        row,
        events.CollectionUpdatedEvent(actor=admin, target_id=key, correlation_id=correlation_id),
    )


async def schedule_collection(
    uow: UnitOfWork, actor: Actor, key: UUID, data: ps.CollectionSchedule, *, correlation_id: str
) -> Collection:
    """Set or clear the publication bounds while preserving lifecycle status."""
    admin, row = await _collection_write(uow, actor, key, data.expected_version)
    row.publish_starts_at, row.publish_ends_at = data.starts_at, data.ends_at
    return await _finish_collection(
        uow,
        row,
        events.CollectionScheduledEvent(actor=admin, target_id=key, correlation_id=correlation_id),
    )


async def publish_collection(
    uow: UnitOfWork, actor: Actor, key: UUID, version: int, *, correlation_id: str
) -> Collection:
    """Publish a draft containing a currently eligible product."""
    admin, row = await _collection_write(uow, actor, key, version)
    if row.status != CollectionStatus.DRAFT:
        raise pe.CollectionTransitionError()
    if not await repo.has_publishable_member(uow, key, utc_now()):
        raise pe.CollectionNotReadyError()
    row.status = CollectionStatus.PUBLISHED.value
    return await _finish_collection(
        uow,
        row,
        events.CollectionPublishedEvent(actor=admin, target_id=key, correlation_id=correlation_id),
    )


async def unpublish_collection(
    uow: UnitOfWork, actor: Actor, key: UUID, version: int, *, correlation_id: str
) -> Collection:
    """Return a published collection to draft."""
    admin, row = await _collection_write(uow, actor, key, version)
    if row.status != CollectionStatus.PUBLISHED:
        raise pe.CollectionTransitionError()
    row.status = CollectionStatus.DRAFT.value
    return await _finish_collection(
        uow,
        row,
        events.CollectionUnpublishedEvent(
            actor=admin, target_id=key, correlation_id=correlation_id
        ),
    )


async def archive_collection(
    uow: UnitOfWork, actor: Actor, key: UUID, version: int, *, correlation_id: str
) -> Collection:
    """Archive an editable collection and release its homepage position."""
    admin, row = await _collection_write(uow, actor, key, version)
    row.status = CollectionStatus.ARCHIVED.value
    row.homepage_position = None
    return await _finish_collection(
        uow,
        row,
        events.CollectionArchivedEvent(actor=admin, target_id=key, correlation_id=correlation_id),
    )


async def place_collection(
    uow: UnitOfWork, actor: Actor, key: UUID, data: ps.HomepagePlacement, *, correlation_id: str
) -> Collection:
    """Feature in an available homepage slot, or remove a feature with a null slot."""
    admin, row = await _collection_write(uow, actor, key, data.expected_version)
    if data.position is not None:
        used = await uow.session.scalar(
            sa.select(Collection.id).where(
                Collection.id != key, Collection.homepage_position == data.position
            )
        )
        if used is not None:
            raise pe.CollectionOrderError()
    row.homepage_position = data.position
    return await _finish_collection(
        uow,
        row,
        events.CollectionHomepageReorderedEvent(
            actor=admin, target_id=key, correlation_id=correlation_id
        ),
    )


async def reorder_homepage(
    uow: UnitOfWork,
    actor: Actor,
    placements: tuple[ps.FeaturedCollectionVersion, ...],
    *,
    correlation_id: str,
) -> None:
    """Atomically reorder every featured collection using its observed version."""
    admin = await _collection_actor(uow, actor)
    rows = {
        row.id: row
        for row in await uow.session.scalars(
            sa.select(Collection)
            .where(Collection.homepage_position.is_not(None))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    }
    if len(rows) != len(placements) or set(rows) != {item.id for item in placements}:
        raise pe.CollectionOrderError()
    if any(item.expected_version != rows[item.id].version for item in placements):
        raise pe.CollectionVersionConflictError()
    moved = False
    for position, item in enumerate(placements):
        row = rows[item.id]
        if row.homepage_position != position:
            row.homepage_position = position
            moved = True
            row.version += 1
            record_event(
                uow,
                events.CollectionHomepageReorderedEvent(
                    actor=admin, target_id=row.id, correlation_id=correlation_id
                ),
            )
    if moved:
        await bump(uow, "collections")
    await uow.commit()


async def add_collection_product(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    data: ps.CollectionMembershipInput,
    *,
    correlation_id: str,
) -> Collection:
    """Assign a product once at a free editorial position."""
    admin, row = await _collection_write(uow, actor, key, data.expected_version)
    if await repo.find_product(uow, data.product_id) is None:
        raise pe.ProductNotFoundError()
    members = await repo.collection_members(uow, key)
    if any(member.product_id == data.product_id for member in members):
        raise pe.CollectionDuplicateMemberError()
    if any(member.position == data.position for member in members):
        raise pe.CollectionOrderError()
    uow.session.add(
        CollectionProduct(
            collection_id=key,
            product_id=data.product_id,
            position=data.position,
            visible_starts_at=data.starts_at,
            visible_ends_at=data.ends_at,
        )
    )
    return await _finish_collection(
        uow,
        row,
        events.CollectionProductAddedEvent(
            actor=admin, target_id=key, product_id=data.product_id, correlation_id=correlation_id
        ),
    )


async def _member(uow: UnitOfWork, key: UUID, member_id: UUID) -> CollectionProduct:
    """Find a membership owned by this collection."""
    member = await uow.session.get(CollectionProduct, member_id, populate_existing=True)
    if member is None or member.collection_id != key:
        raise pe.CollectionMemberNotFoundError()
    return member


async def schedule_collection_member(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    member_id: UUID,
    data: ps.CollectionSchedule,
    *,
    correlation_id: str,
) -> Collection:
    """Replace the member visibility window without moving the product."""
    admin, row = await _collection_write(uow, actor, key, data.expected_version)
    member = await _member(uow, key, member_id)
    member.visible_starts_at, member.visible_ends_at = data.starts_at, data.ends_at
    return await _finish_collection(
        uow,
        row,
        events.CollectionMemberScheduledEvent(
            actor=admin, target_id=key, product_id=member.product_id, correlation_id=correlation_id
        ),
    )


async def remove_collection_product(
    uow: UnitOfWork, actor: Actor, key: UUID, member_id: UUID, version: int, *, correlation_id: str
) -> Collection:
    """Remove the membership and preserve the product."""
    admin, row = await _collection_write(uow, actor, key, version)
    member = await _member(uow, key, member_id)
    await uow.session.delete(member)
    return await _finish_collection(
        uow,
        row,
        events.CollectionProductRemovedEvent(
            actor=admin, target_id=key, product_id=member.product_id, correlation_id=correlation_id
        ),
    )


async def reorder_collection_products(
    uow: UnitOfWork, actor: Actor, key: UUID, data: ps.CollectionReorder, *, correlation_id: str
) -> Collection:
    """Apply the complete member ordering under the deferred position constraint."""
    admin, row = await _collection_write(uow, actor, key, data.expected_version)
    members = {member.id: member for member in await repo.collection_members(uow, key)}
    if set(data.member_ids) != set(members):
        raise pe.CollectionOrderError()
    for position, member_id in enumerate(data.member_ids):
        members[member_id].position = position
    return await _finish_collection(
        uow,
        row,
        events.CollectionProductsReorderedEvent(
            actor=admin, target_id=key, correlation_id=correlation_id
        ),
    )


async def _variant_write(
    uow: UnitOfWork, actor: Actor, key: UUID, version: int
) -> tuple[AuditActor, Product]:
    """Authorize catalogue management, lock fresh product state and reject stale edits."""
    await authorize(uow, actor, Permission.CATALOGUE_MANAGE, lock=True)
    row = await repo.find_product(uow, key, lock=True)
    if row is None:
        raise pe.ProductNotFoundError()
    if row.archived_at is not None:
        raise pe.ProductArchivedError()
    if type(version) is not int or version != row.version:
        raise pe.ProductVersionConflictError()
    await repo.lock_variant_matrix(uow, key)
    return AuditActor(ActorKind.ADMINISTRATOR, actor.user_id), row


async def _variant_finish(uow: UnitOfWork, product: Product, event: events.ProductEvent) -> None:
    """Commit the product version with its mutation and audit evidence."""
    product.version += 1
    record_event(uow, event)
    await bump(uow, "products")
    await uow.commit()


async def _flush_variants(uow: UnitOfWork) -> None:
    """Translate the global SKU uniqueness race even when different products are locked."""
    try:
        await uow.session.flush()
    except IntegrityError as exc:
        cause = exc.orig.__cause__ if exc.orig is not None else None
        name = getattr(cause, "constraint_name", None)
        await uow.rollback()
        if name == "uq_catalogue_product_variants_sku":
            raise pe.SkuConflictError() from exc
        if name == "uq_catalogue_product_variants_product_id_combination_key":
            raise pe.VariantCombinationConflictError() from exc
        raise


def _slot(ids: Sequence[UUID], supplied: tuple[UUID, ...]) -> dict[UUID, int]:
    """Validate an exact permutation before changing any positions."""
    if len(ids) != len(supplied) or set(ids) != set(supplied):
        raise pe.VariantOrderError()
    return {key: i for i, key in enumerate(supplied)}


async def save_option(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    data: ps.OptionWrite,
    *,
    option_id: UUID | None = None,
    correlation_id: str,
) -> ProductOption:
    """Append an option or rename an existing definition without changing its identity."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    options = await repo.ordered_options(uow, key)
    normalized = rules.normalize_option_name(data.name)
    if any(o.id != option_id and o.normalized_name == normalized for o in options):
        raise pe.OptionNameConflictError()
    if option_id is None:
        if len(options) >= rules.MAX_OPTIONS_PER_PRODUCT:
            raise pe.VariantLimitError()
        if await repo.ordered_variants(uow, key):
            raise pe.OptionStructureConflictError()
        option = ProductOption(id=uuid4(), product_id=key, position=len(options))
        uow.session.add(option)
        event: type[events.ProductEvent] = events.OptionCreatedEvent
    else:
        existing = next((o for o in options if o.id == option_id), None)
        if existing is None:
            raise pe.OptionNotFoundError()
        option = existing
        event = events.OptionUpdatedEvent
    option.name, option.normalized_name = data.name, normalized
    await _variant_finish(
        uow, product, event(actor=admin, target_id=key, correlation_id=correlation_id)
    )
    return option


async def save_option_value(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    option_id: UUID,
    data: ps.OptionValueWrite,
    *,
    value_id: UUID | None = None,
    correlation_id: str,
) -> ProductOptionValue:
    """Create or replace a label and swatch within the selected option."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    if option_id not in {o.id for o in await repo.ordered_options(uow, key)}:
        raise pe.OptionNotFoundError()
    values = [v for v in await repo.ordered_values(uow, key) if v.option_id == option_id]
    normalized = rules.normalize_option_value(data.value)
    if any(v.id != value_id and v.normalized_value == normalized for v in values):
        raise pe.OptionValueConflictError()
    if value_id is None:
        if len(values) >= rules.MAX_VALUES_PER_OPTION:
            raise pe.VariantLimitError()
        value = ProductOptionValue(
            id=uuid4(), product_id=key, option_id=option_id, position=len(values)
        )
        uow.session.add(value)
        event: type[events.ProductEvent] = events.OptionValueCreatedEvent
    else:
        existing = next((v for v in values if v.id == value_id), None)
        if existing is None:
            raise pe.OptionValueNotFoundError()
        value = existing
        event = events.OptionValueUpdatedEvent
    value.value, value.normalized_value, value.swatch_hex = data.value, normalized, data.swatch_hex
    await _variant_finish(
        uow, product, event(actor=admin, target_id=key, correlation_id=correlation_id)
    )
    return value


async def reorder_options(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    data: ps.CatalogueOrder,
    *,
    correlation_id: str,
    option_id: UUID | None = None,
) -> None:
    """Reorder all options or all values belonging to the specified option."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    options = await repo.ordered_options(uow, key)
    if option_id is None:
        positions = _slot([o.id for o in options], data.ids)
        for option in options:
            option.position = positions[option.id]
        event: type[events.ProductEvent] = events.OptionsReorderedEvent
    else:
        if option_id not in {o.id for o in options}:
            raise pe.OptionNotFoundError()
        values = [v for v in await repo.ordered_values(uow, key) if v.option_id == option_id]
        positions = _slot([v.id for v in values], data.ids)
        for value in values:
            value.position = positions[value.id]
        event = events.OptionValuesReorderedEvent
    await _variant_finish(
        uow, product, event(actor=admin, target_id=key, correlation_id=correlation_id)
    )


async def _insert_variant(
    uow: UnitOfWork,
    product: Product,
    sku: str,
    name: str | None,
    active: bool,
    position: int,
    choices: tuple[rules.OptionSelection, ...],
) -> ProductVariant:
    """Flush the principal before staging its composite-FK selections."""
    row = ProductVariant(
        id=uuid4(),
        product_id=product.id,
        sku=sku,
        name=name,
        position=position,
        is_active=active,
        combination_key=rules.combination_key(choices),
    )
    uow.session.add(row)
    await _flush_variants(uow)
    uow.session.add_all(
        [
            VariantOptionValue(
                product_id=product.id, variant_id=row.id, option_id=s.option_id, value_id=s.value_id
            )
            for s in choices
        ]
    )
    return row


async def create_variant(
    uow: UnitOfWork, actor: Actor, key: UUID, data: ps.VariantCreate, *, correlation_id: str
) -> ProductVariant:
    """Validate a full product-owned selection and create one audited variant."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    options = await repo.ordered_options(uow, key)
    values = {v.id: v.option_id for v in await repo.ordered_values(uow, key)}
    choices = tuple(rules.OptionSelection(s.option_id, s.value_id) for s in data.selections)
    if any(values.get(s.value_id) != s.option_id for s in choices):
        raise pe.VariantSelectionInvalidError()
    if len(choices) != len(options) or {s.option_id for s in choices} != {o.id for o in options}:
        raise pe.VariantSelectionIncompleteError()
    existing = await repo.ordered_variants(uow, key)
    combination = rules.combination_key(choices)
    if any(v.combination_key == combination for v in existing):
        raise pe.VariantCombinationConflictError()
    if len(existing) >= rules.MAX_VARIANTS_PER_PRODUCT:
        raise pe.VariantLimitError()
    row = await _insert_variant(
        uow, product, data.sku, data.name, data.is_active, len(existing), choices
    )
    await _variant_finish(
        uow,
        product,
        events.VariantCreatedEvent(actor=admin, target_id=row.id, correlation_id=correlation_id),
    )
    return row


async def generate_variant_matrix(
    uow: UnitOfWork, actor: Actor, key: UUID, data: ps.VariantMatrixInput, *, correlation_id: str
) -> tuple[ProductVariant, ...]:
    """Insert missing combinations atomically; a conflicting generated SKU aborts the batch."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    options = await repo.ordered_options(uow, key)
    values = await repo.ordered_values(uow, key)
    axes = tuple(
        rules.OptionMatrixInput(o.id, tuple(v.id for v in values if v.option_id == o.id))
        for o in options
    )
    existing = await repo.ordered_variants(uow, key)
    keys = {v.combination_key for v in existing}
    created: list[ProductVariant] = []
    for index, ids in enumerate(rules.variant_matrix(axes), 1):
        choices = tuple(
            rules.OptionSelection(o.id, value) for o, value in zip(options, ids, strict=True)
        )
        if rules.combination_key(choices) in keys:
            continue
        position = len(existing) + len(created)
        sku = rules.normalize_sku(f"{data.sku_prefix}-{index:03d}")
        created.append(await _insert_variant(uow, product, sku, None, True, position, choices))
    if created:
        await _variant_finish(
            uow,
            product,
            events.VariantMatrixGeneratedEvent(
                actor=admin, target_id=key, correlation_id=correlation_id
            ),
        )
    else:
        await uow.commit()
    return tuple(created)


async def _variant_for_edit(
    uow: UnitOfWork, key: UUID, variant_id: UUID, version: int
) -> ProductVariant:
    """Lock the variant shared with future snapshot writers and verify its owner and version."""
    row = await uow.session.get(
        ProductVariant, variant_id, with_for_update=True, populate_existing=True
    )
    if row is None or row.product_id != key:
        raise pe.VariantNotFoundError()
    if row.version != version:
        raise pe.VariantVersionConflictError()
    return row


async def rename_variant(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    variant_id: UUID,
    data: ps.VariantRename,
    *,
    correlation_id: str,
) -> ProductVariant:
    """Set or clear the variant-specific display name."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    row = await _variant_for_edit(uow, key, variant_id, data.variant_version)
    row.name = data.name
    row.version += 1
    await _variant_finish(
        uow,
        product,
        events.VariantUpdatedEvent(actor=admin, target_id=row.id, correlation_id=correlation_id),
    )
    return row


async def change_variant_sku(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    variant_id: UUID,
    data: ps.VariantSkuChange,
    *,
    checker: VariantReferenceChecker,
    correlation_id: str,
) -> ProductVariant:
    """Allow a new SKU only before the first order reference and record fingerprint evidence."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    row = await _variant_for_edit(uow, key, variant_id, data.variant_version)
    if row.sku == data.sku:
        await uow.commit()
        return row
    if await checker.is_referenced_by_order(row.id):
        raise pe.VariantSkuReferencedError()
    event = events.VariantSkuChangedEvent(
        actor=admin,
        target_id=row.id,
        correlation_id=correlation_id,
        old_fingerprint=sha256(row.sku.encode()).hexdigest(),
        new_fingerprint=sha256(data.sku.encode()).hexdigest(),
    )
    row.sku = data.sku
    row.version += 1
    await _flush_variants(uow)
    await _variant_finish(uow, product, event)
    return row


async def set_variant_active(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    variant_id: UUID,
    data: ps.VariantActivation,
    *,
    correlation_id: str,
) -> ProductVariant:
    """Keep at least one complete active variant on a published product."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    row = await _variant_for_edit(uow, key, variant_id, data.variant_version)
    row.is_active = data.is_active
    await _flush_variants(uow)
    if (
        not data.is_active
        and product.status == ProductStatus.PUBLISHED
        and not await uow.session.scalar(
            sa.select(repo.active_variant_exists()).select_from(Product).where(Product.id == key)
        )
    ):
        await uow.rollback()
        raise pe.PublishedVariantRequiredError()
    row.version += 1
    event = events.VariantActivatedEvent if data.is_active else events.VariantDeactivatedEvent
    await _variant_finish(
        uow, product, event(actor=admin, target_id=row.id, correlation_id=correlation_id)
    )
    return row


async def reorder_variants(
    uow: UnitOfWork, actor: Actor, key: UUID, data: ps.CatalogueOrder, *, correlation_id: str
) -> None:
    """Reorder the complete variant set, incrementing versions for moved variants."""
    admin, product = await _variant_write(uow, actor, key, data.expected_version)
    rows = await repo.ordered_variants(uow, key)
    positions = _slot([v.id for v in rows], data.ids)
    for variant in rows:
        if variant.position != positions[variant.id]:
            variant.position = positions[variant.id]
            variant.version += 1
    await _variant_finish(
        uow,
        product,
        events.VariantsReorderedEvent(actor=admin, target_id=key, correlation_id=correlation_id),
    )


async def duplicate_product(
    uow: UnitOfWork,
    actor: Actor,
    key: UUID,
    data: ps.DuplicateProduct,
    *,
    recent_seconds: int,
    correlation_id: str,
) -> Product:
    """Clone selected draft content and give every new definition its own identity."""
    await authorize(
        uow, actor, Permission.CATALOGUE_MANAGE, recent_seconds=recent_seconds, lock=True
    )
    admin, source = await _editable(uow, actor, key, data.expected_version)
    await _reserve_slug(uow, data.slug)
    await repo.lock_variant_matrix(uow, key)
    view = await repo.product_admin_view(uow, source)
    copy = (
        {
            field: getattr(source, field)
            for field in ps.ProductContent.model_fields
            if field != "name"
        }
        if data.copy_content
        else {"short_description": "", "description": ""}
    )
    target = Product(id=uuid4(), name=data.name, slug=data.slug, **copy)
    uow.session.add(target)
    await uow.session.flush()
    if data.copy_categories and view.categories is not None:
        await _assign_categories(uow, target.id, view.categories)
    if data.copy_tags:
        await repo.replace_tags(uow, target.id, view.tags.labels)
    if data.copy_options:
        ids: dict[UUID, UUID] = {}
        for option in await repo.ordered_options(uow, key):
            ids[option.id] = uuid4()
            uow.session.add(
                ProductOption(
                    id=ids[option.id],
                    product_id=target.id,
                    position=option.position,
                    name=option.name,
                    normalized_name=option.normalized_name,
                )
            )
        await uow.session.flush()
        for value in await repo.ordered_values(uow, key):
            uow.session.add(
                ProductOptionValue(
                    id=uuid4(),
                    product_id=target.id,
                    option_id=ids[value.option_id],
                    value=value.value,
                    normalized_value=value.normalized_value,
                    position=value.position,
                    swatch_hex=value.swatch_hex,
                )
            )
    record_event(
        uow,
        events.ProductDuplicatedEvent(
            actor=admin,
            target_id=target.id,
            source_product_id=key,
            correlation_id=correlation_id,
        ),
    )
    await bump(uow, "products")
    await uow.commit()
    return target
