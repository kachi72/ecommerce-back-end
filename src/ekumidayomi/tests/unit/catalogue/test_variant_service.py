from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from ekumidayomi.audit.model import ActorKind
from ekumidayomi.audit.service import AuditActor
from ekumidayomi.auth.permissions import Permission
from ekumidayomi.auth.sessions import Actor
from ekumidayomi.catalogue import errors, repository, schemas, service
from ekumidayomi.catalogue.dependencies import get_variant_reference_checker
from ekumidayomi.catalogue.model import Product, ProductVariant
from ekumidayomi.catalogue.ports import VariantReferenceChecker
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.users.errors import PermissionDeniedError


async def test_preorders_provider() -> None:
    """The release provider can be replaced anywhere the service expects the port."""
    checker: VariantReferenceChecker = get_variant_reference_checker()
    assert not await checker.is_referenced_by_order(uuid4())


async def test_variant_requires_authorization(monkeypatch: pytest.MonkeyPatch) -> None:
    """A denied request cannot commit or reserve a combination."""
    uow, actor = Mock(spec=SqlAlchemyUnitOfWork), Mock(spec=Actor)
    deny = AsyncMock(side_effect=PermissionDeniedError())
    monkeypatch.setattr(service, "authorize", deny)
    with pytest.raises(PermissionDeniedError):
        await service.create_variant(
            uow,
            actor,
            uuid4(),
            schemas.VariantCreate(expected_version=1, sku="GG"),
            correlation_id="denied",
        )
    deny.assert_awaited_once_with(uow, actor, Permission.CATALOGUE_MANAGE, lock=True)
    uow.commit.assert_not_awaited()


@pytest.mark.parametrize("referenced", [True, False])
async def test_change_sku_checks_history_before_writing(
    monkeypatch: pytest.MonkeyPatch, referenced: bool
) -> None:
    """Deny referenced changes; otherwise commit only fingerprint evidence."""
    uow, actor = Mock(spec=SqlAlchemyUnitOfWork), Mock(spec=Actor)
    admin = AuditActor(ActorKind.ADMINISTRATOR, uuid4())
    product = Product(id=uuid4(), version=1)
    variant = ProductVariant(id=uuid4(), product_id=product.id, sku="OLD-SKU", version=1)
    monkeypatch.setattr(service, "_variant_write", AsyncMock(return_value=(admin, product)))
    monkeypatch.setattr(service, "_variant_for_edit", AsyncMock(return_value=variant))
    uow.session.flush = AsyncMock()
    checker = Mock(spec=VariantReferenceChecker)
    checker.is_referenced_by_order = AsyncMock(return_value=referenced)
    audit = Mock()
    monkeypatch.setattr(service, "record_event", audit)
    cmd = schemas.VariantSkuChange(expected_version=1, variant_version=1, sku="new-sku")
    change = service.change_variant_sku(
        uow, actor, product.id, variant.id, cmd, checker=checker, correlation_id="edit"
    )
    if referenced:
        with pytest.raises(errors.VariantSkuReferencedError):
            await change
        assert variant.sku == "OLD-SKU"
        audit.assert_not_called()
        uow.commit.assert_not_awaited()
    else:
        await change
        assert (variant.sku, variant.version, product.version) == ("NEW-SKU", 2, 2)
        evidence = audit.call_args.args[1].to_record()
        assert evidence.action == "catalogue.variant_sku_changed"
        assert set(evidence.metadata) == {"old_fingerprint", "new_fingerprint"}
        assert all(len(value) == 64 for value in evidence.metadata.values())
        uow.commit.assert_awaited_once()
    checker.is_referenced_by_order.assert_awaited_once_with(variant.id)


async def test_invalid_selections(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject foreign and incomplete selections before any write."""
    uow, actor = Mock(spec=SqlAlchemyUnitOfWork), Mock(spec=Actor)
    option_id, other_id = uuid4(), uuid4()
    product = Product(id=uuid4(), version=1)
    monkeypatch.setattr(service, "_variant_write", AsyncMock(return_value=(Mock(), product)))
    monkeypatch.setattr(
        repository, "ordered_options", AsyncMock(return_value=(Mock(id=option_id),))
    )
    monkeypatch.setattr(repository, "ordered_values", AsyncMock(return_value=()))
    for picks, error in (
        ((), errors.VariantSelectionIncompleteError),
        (
            (schemas.OptionSelectionInput(option_id=option_id, value_id=other_id),),
            errors.VariantSelectionInvalidError,
        ),
    ):
        with pytest.raises(error):
            await service.create_variant(
                uow,
                actor,
                product.id,
                schemas.VariantCreate(expected_version=1, sku="VV", selections=picks),
                correlation_id="invalid",
            )
    uow.commit.assert_not_awaited()
