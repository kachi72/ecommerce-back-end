from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from ekumidayomi.audit.model import ActorKind
from ekumidayomi.auth.permissions import Permission
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import events, repository, service
from ekumidayomi.catalogue.errors import (
    CategoryDepthExceededError,
    CategoryHierarchyError,
    CategoryNotFoundError,
    CategorySlugConflictError,
    CategoryVersionConflictError,
)
from ekumidayomi.catalogue.model import Category
from ekumidayomi.catalogue.schemas import (
    CategoryCreate,
    CategoryMove,
    CategoryReorder,
    CategoryUpdate,
    SiblingVersion,
)
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.users.errors import PermissionDeniedError
from ekumidayomi.users.model import Role


@pytest.fixture
def actor() -> Actor:
    """Supply an admin actor for isolated category service tests."""
    return Actor(uuid4(), uuid4(), Role.ADMIN, utc_now())


@pytest.fixture
def uow() -> Mock:
    """Provide a mock unit of work for observing writes and transaction boundaries."""
    return Mock(spec=SqlAlchemyUnitOfWork)


@pytest.fixture
def authorize(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    """Stub authorization and tree locking so tests can control admission to a mutation."""
    check = AsyncMock()
    monkeypatch.setattr(service, "authorize", check)
    monkeypatch.setattr(repository, "lock_category_tree", AsyncMock())
    return check


async def test_create_authorizes_audits_and_commits(
    uow: Mock, actor: Actor, authorize: AsyncMock
) -> None:
    """Check the management permission, creation audit record and single commit."""
    row = await service.create_category(
        uow, actor, CategoryCreate(name=" Dress ", slug="DRESS", position=0), correlation_id="test"
    )
    authorize.assert_awaited_once_with(uow, actor, Permission.CATALOGUE_MANAGE, lock=True)
    audit = uow.session.add.call_args.args[0]
    assert (audit.action, audit.target_id, audit.actor_kind, audit.metadata_) == (
        events.CategoryCreatedEvent.action,
        row.id,
        ActorKind.ADMINISTRATOR.value,
        {},
    )
    assert row.slug == "dress"
    uow.commit.assert_awaited_once()


async def test_denied_write(uow: Mock, actor: Actor, authorize: AsyncMock) -> None:
    """Verify that a denied creation leaves the unit of work untouched."""
    authorize.side_effect = PermissionDeniedError()
    with pytest.raises(PermissionDeniedError):
        await service.create_category(
            uow, actor, CategoryCreate(name="x", slug="x", position=0), correlation_id="denied"
        )
    uow.session.add.assert_not_called()
    uow.commit.assert_not_awaited()


async def test_edit_conflict_and_audit(
    uow: Mock, actor: Actor, authorize: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Check stale edits, changed-field audit metadata and missing mutation targets."""
    row = Category(id=uuid4(), version=1, name="Original")
    monkeypatch.setattr(repository, "find_category", AsyncMock(return_value=row))
    with pytest.raises(CategoryVersionConflictError):
        await service.update_category(
            uow,
            actor,
            row.id,
            CategoryUpdate(expected_version=2, name="New"),
            correlation_id="edit",
        )
    uow.commit.assert_not_awaited()
    await service.update_category(
        uow, actor, row.id, CategoryUpdate(expected_version=1, name="New"), correlation_id="edit"
    )
    assert (row.name, row.version) == ("New", 2)
    assert uow.session.add.call_args.args[0].metadata_ == {"changed_fields": ["name"]}
    monkeypatch.setattr(repository, "find_category", AsyncMock(return_value=None))
    with pytest.raises(CategoryNotFoundError):
        await service.set_category_active(
            uow, actor, row.id, is_active=False, expected_version=2, correlation_id="missing"
        )


@pytest.mark.parametrize("scenario", ["self", "cycle", "deep"])
async def test_invalid_move(
    uow: Mock, actor: Actor, authorize: AsyncMock, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    """Reject self-parenting, ancestor cycles and moves exceeding the depth limit."""
    row = Category(id=uuid4(), version=1, position=0)
    parent = row if scenario == "self" else Category(id=uuid4())
    monkeypatch.setattr(repository, "find_category", AsyncMock(side_effect=[row, parent]))
    monkeypatch.setattr(
        repository,
        "category_ancestors",
        AsyncMock(return_value=[row] if scenario == "cycle" else []),
    )
    monkeypatch.setattr(repository, "subtree_height", AsyncMock(return_value=5))
    with pytest.raises(
        CategoryDepthExceededError if scenario == "deep" else CategoryHierarchyError
    ):
        await service.move_category(
            uow,
            actor,
            row.id,
            CategoryMove(parent_id=parent.id, position=1, expected_version=1),
            correlation_id="move",
        )
    uow.commit.assert_not_awaited()


async def test_reorder_requires_exact_versioned_set(
    uow: Mock, actor: Actor, authorize: AsyncMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Require every current sibling once at its expected version before changing positions."""
    rows = [Category(id=uuid4(), version=1, position=i) for i in range(2)]
    monkeypatch.setattr(repository, "list_category_children", AsyncMock(return_value=rows))
    entries = tuple(SiblingVersion(id=row.id, expected_version=1) for row in reversed(rows))
    for bad in (entries[:1], (entries[0], entries[0])):
        with pytest.raises(CategoryHierarchyError):
            await service.reorder_categories(
                uow, actor, CategoryReorder(parent_id=None, siblings=bad), correlation_id="sort"
            )
    stale = (entries[0], SiblingVersion(id=entries[1].id, expected_version=3))
    with pytest.raises(CategoryVersionConflictError):
        await service.reorder_categories(
            uow, actor, CategoryReorder(parent_id=None, siblings=stale), correlation_id="sort"
        )
    assert rows[1].position == 1
    await service.reorder_categories(
        uow, actor, CategoryReorder(parent_id=None, siblings=entries), correlation_id="sort"
    )
    assert [(r.position, r.version) for r in rows] == [(1, 2), (0, 2)]
    assert uow.session.add.call_count == 2
    uow.commit.assert_awaited_once()


@pytest.mark.parametrize(
    ("constraint", "error"),
    [
        ("uq_catalogue_categories_slug", CategorySlugConflictError),
        ("uq_catalogue_categories_parent_id_position", CategoryHierarchyError),
        ("unrelated", IntegrityError),
    ],
)
async def test_commit_constraint_errors(
    uow: Mock, actor: Actor, authorize: AsyncMock, constraint: str, error: type[Exception]
) -> None:
    """Check rollback, translation of known constraints and propagation of unknown failures."""

    class DriverError(Exception):
        """Expose an asyncpg-style constraint name on the wrapped driver's exception."""

        constraint_name = constraint

    wrapped = Exception()
    wrapped.__cause__ = DriverError()
    uow.commit.side_effect = IntegrityError("insert", {}, wrapped)
    with pytest.raises(error):
        await service.create_category(
            uow, actor, CategoryCreate(name="x", slug="x", position=0), correlation_id="conflict"
        )
    uow.rollback.assert_awaited_once()
