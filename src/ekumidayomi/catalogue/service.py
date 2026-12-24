"""Admin category mutations own the transaction and its audit evidence."""

from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError

from ekumidayomi.audit.model import ActorKind
from ekumidayomi.audit.service import AuditActor, record_event
from ekumidayomi.auth.permissions import Permission, authorize
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import events
from ekumidayomi.catalogue import repository as repo
from ekumidayomi.catalogue.errors import (
    CategoryDepthExceededError,
    CategoryHierarchyError,
    CategoryNotFoundError,
    CategorySlugConflictError,
    CategoryVersionConflictError,
)
from ekumidayomi.catalogue.model import Category
from ekumidayomi.catalogue.schemas import (
    MAX_CATEGORY_DEPTH,
    CategoryCreate,
    CategoryMove,
    CategoryReorder,
    CategoryUpdate,
    Version,
)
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
