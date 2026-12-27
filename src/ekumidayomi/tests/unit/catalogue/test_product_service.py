from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ekumidayomi.audit.model import ActorKind
from ekumidayomi.audit.service import AuditActor
from ekumidayomi.auth.permissions import Permission
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import errors, repository, schemas, service
from ekumidayomi.catalogue.model import Product, ProductSlugAlias
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.users.errors import PermissionDeniedError


async def test_authorization_precedes_product_write(monkeypatch: pytest.MonkeyPatch) -> None:
    """Denied operations cannot change product state or commit."""
    actor = Mock(spec=Actor)
    uow = Mock(spec=SqlAlchemyUnitOfWork)
    deny = AsyncMock(side_effect=PermissionDeniedError())
    monkeypatch.setattr(service, "authorize", deny)
    with pytest.raises(PermissionDeniedError):
        await service.archive_product(uow, actor, uuid4(), 1, correlation_id="auth")
    deny.assert_awaited_once_with(uow, actor, Permission.CATALOGUE_MANAGE, lock=True)
    uow.commit.assert_not_awaited()


async def test_versioned_product_mutations(monkeypatch: pytest.MonkeyPatch) -> None:
    """Require fresh versions and commit each accepted change with its named audit evidence."""
    actor = Mock(spec=Actor)
    uow = Mock(spec=SqlAlchemyUnitOfWork)
    row = Product(
        id=uuid4(),
        slug="linen",
        name="Dress",
        short_description="Linen",
        description="Full length",
        status="draft",
        version=1,
    )
    monkeypatch.setattr(
        service, "_begin", AsyncMock(return_value=AuditActor(ActorKind.ADMINISTRATOR, uuid4()))
    )
    monkeypatch.setattr(repository, "find_product", AsyncMock(return_value=row))
    monkeypatch.setattr(repository, "lock_product_slugs", AsyncMock())
    resolve = AsyncMock(return_value=(row, True))
    monkeypatch.setattr(repository, "resolve_product_slug", resolve)
    audit = Mock()
    monkeypatch.setattr(service, "record_event", audit)
    cid = "product-admin"
    with pytest.raises(errors.ProductVersionConflictError):
        await service.archive_product(uow, actor, row.id, 2, correlation_id=cid)
    with pytest.raises(errors.ProductSlugConflictError):
        await service.change_product_slug(uow, actor, row.id, 1, "taken", correlation_id=cid)
    uow.commit.assert_not_awaited()
    resolve.return_value = None
    await service.change_product_slug(uow, actor, row.id, 1, "new", correlation_id=cid)
    alias = uow.session.add.call_args.args[0]
    assert isinstance(alias, ProductSlugAlias) and alias.slug == "linen"
    edit = schemas.ProductEdit(expected_version=2, name="Summer dress")
    await service.edit_product(uow, actor, row.id, edit, correlation_id=cid)
    with pytest.raises(errors.ProductTransitionError):
        await service.unpublish_product(uow, actor, row.id, 3, correlation_id=cid)
    uow.session.scalar = AsyncMock(return_value=False)
    with pytest.raises(errors.ProductNotReadyError) as failure:
        await service.publish_product(uow, actor, row.id, 3, correlation_id=cid)
    assert failure.value.details == {"missing": ["primary_category", "variant"]}
    uow.session.scalar.return_value = True
    await service.publish_product(uow, actor, row.id, 3, correlation_id=cid)
    await service.unpublish_product(uow, actor, row.id, 4, correlation_id=cid)
    await service.archive_product(uow, actor, row.id, 5, correlation_id=cid)
    with pytest.raises(errors.ProductArchivedError):
        await service.edit_product(uow, actor, row.id, edit, correlation_id=cid)
    assert [call.args[1].action for call in audit.call_args_list] == [
        "catalogue.product_slug_changed",
        "catalogue.product_updated",
        "catalogue.product_published",
        "catalogue.product_unpublished",
        "catalogue.product_archived",
    ]
    assert row.version == 6 and uow.commit.await_count == 5
