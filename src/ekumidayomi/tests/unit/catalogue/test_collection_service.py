from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ekumidayomi.auth.permissions import Permission
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import errors, events, repository, schemas, service
from ekumidayomi.catalogue.model import Collection, CollectionProduct, Product
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.users.errors import PermissionDeniedError


async def test_denied_collection_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """Authorization precedes all collection changes."""
    uow, actor = Mock(spec=SqlAlchemyUnitOfWork), Mock(spec=Actor)
    deny = AsyncMock(side_effect=PermissionDeniedError())
    monkeypatch.setattr(service, "authorize", deny)
    with pytest.raises(PermissionDeniedError):
        await service.archive_collection(uow, actor, uuid4(), 1, correlation_id="denied")
    deny.assert_awaited_once_with(uow, actor, Permission.CATALOGUE_MANAGE, lock=True)
    uow.commit.assert_not_awaited()


async def test_collection_admin_lifecycle(monkeypatch: pytest.MonkeyPatch) -> None:
    """Cover version conflicts, publication readiness, mutability and audit-before-commit."""
    uow, actor = Mock(spec=SqlAlchemyUnitOfWork), Mock(spec=Actor)
    actor.user_id = uuid4()
    key = uuid4()
    row = Collection(id=key, version=1, status="draft", homepage_position=3)
    monkeypatch.setattr(service, "authorize", AsyncMock())
    monkeypatch.setattr(repository, "lock_collections", AsyncMock())
    monkeypatch.setattr(repository, "find_collection", AsyncMock(return_value=row))
    ready = AsyncMock(return_value=False)
    monkeypatch.setattr(repository, "has_publishable_member", ready)
    actions: list[str] = []

    def record(_uow: object, event: events.CollectionEvent) -> None:
        """Capture named evidence before the matching commit."""
        assert uow.commit.await_count == len(actions)
        actions.append(event.action)

    monkeypatch.setattr(service, "record_event", record)
    with pytest.raises(errors.CollectionVersionConflictError):
        await service.publish_collection(uow, actor, key, 2, correlation_id="edit")
    with pytest.raises(errors.CollectionNotReadyError):
        await service.publish_collection(uow, actor, key, 1, correlation_id="edit")
    uow.commit.assert_not_awaited()
    ready.return_value = True
    await service.publish_collection(uow, actor, key, 1, correlation_id="edit")
    await service.unpublish_collection(uow, actor, key, 2, correlation_id="edit")
    await service.schedule_collection(
        uow, actor, key, schemas.CollectionSchedule(expected_version=3), correlation_id="edit"
    )
    await service.archive_collection(uow, actor, key, 4, correlation_id="edit")
    assert row.version == 5 and row.homepage_position is None and row.status == "archived"
    with pytest.raises(errors.CollectionTransitionError):
        await service.publish_collection(uow, actor, key, 5, correlation_id="edit")
    assert actions == [
        "catalogue.collection_published",
        "catalogue.collection_unpublished",
        "catalogue.collection_scheduled",
        "catalogue.collection_archived",
    ]
    assert uow.commit.await_count == 4


async def test_membership_and_slot_conflicts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject duplicate membership, partial reorder and an occupied homepage position."""
    uow, actor = Mock(spec=SqlAlchemyUnitOfWork), Mock(spec=Actor)
    actor.user_id = uuid4()
    row = Collection(id=uuid4(), version=1, status="draft")
    member = CollectionProduct(id=uuid4(), product_id=uuid4(), position=0)
    monkeypatch.setattr(service, "authorize", AsyncMock())
    monkeypatch.setattr(repository, "lock_collections", AsyncMock())
    monkeypatch.setattr(repository, "find_collection", AsyncMock(return_value=row))
    monkeypatch.setattr(
        repository, "find_product", AsyncMock(return_value=Product(id=member.product_id))
    )
    monkeypatch.setattr(repository, "collection_members", AsyncMock(return_value=(member,)))
    with pytest.raises(errors.CollectionDuplicateMemberError):
        await service.add_collection_product(
            uow,
            actor,
            row.id,
            schemas.CollectionMembershipInput(
                expected_version=1, product_id=member.product_id, position=1
            ),
            correlation_id="add",
        )
    with pytest.raises(errors.CollectionOrderError):
        await service.reorder_collection_products(
            uow,
            actor,
            row.id,
            schemas.CollectionReorder(expected_version=1, member_ids=()),
            correlation_id="order",
        )
    uow.session.scalar = AsyncMock(return_value=uuid4())
    with pytest.raises(errors.CollectionOrderError):
        await service.place_collection(
            uow,
            actor,
            row.id,
            schemas.HomepagePlacement(expected_version=1, position=0),
            correlation_id="slot",
        )
    uow.commit.assert_not_awaited()
