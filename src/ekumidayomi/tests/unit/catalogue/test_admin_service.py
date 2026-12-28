from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from ekumidayomi.auth.permissions import Permission
from ekumidayomi.auth.settings import AuthSettings
from ekumidayomi.catalogue import admin_service, schemas, service
from ekumidayomi.users.errors import ReauthenticationRequiredError


@pytest.mark.parametrize(
    "method,permission",
    [
        ("publish_product", Permission.CATALOGUE_PUBLISH),
        ("unpublish_collection", Permission.CATALOGUE_PUBLISH),
        ("archive_product", Permission.CATALOGUE_MANAGE),
    ],
)
async def test_sensitive_commands_check_fresh_session(
    monkeypatch: pytest.MonkeyPatch, method: str, permission: Permission
) -> None:
    """Fail before invoking the state-changing command or registering callbacks."""
    uow, actor = AsyncMock(), Mock()
    ctx = admin_service.AdminContext(uow, actor, AuthSettings(), Mock(), "request-7")
    guard = AsyncMock(side_effect=ReauthenticationRequiredError())
    command = AsyncMock()
    monkeypatch.setattr(admin_service, "authorize", guard)
    monkeypatch.setattr(service, method, command)
    with pytest.raises(ReauthenticationRequiredError):
        await getattr(admin_service, method)(
            ctx, uuid4(), schemas.ObservedVersion(expected_version=1)
        )
    guard.assert_awaited_once_with(
        uow, actor, permission, recent_seconds=ctx.config.recent_auth_seconds, lock=True
    )
    command.assert_not_awaited()
    uow.commit.assert_not_awaited()
    uow.after_commit.assert_not_called()


async def test_create_delegates_commit_and_correlation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Return the created ID and let the existing command own the commit."""
    uow, actor, key = AsyncMock(), Mock(), uuid4()
    ctx = admin_service.AdminContext(uow, actor, AuthSettings(), Mock(), "request-7")
    command = AsyncMock(return_value=Mock(id=key))
    monkeypatch.setattr(service, "create_category", command)
    body = schemas.CategoryCreate(name="Dresses", slug="dresses", position=0)
    assert (await admin_service.create_category(ctx, body)).id == key
    command.assert_awaited_once_with(uow, actor, body, correlation_id="request-7")
    uow.commit.assert_not_awaited()


@pytest.mark.parametrize("flag", ["sku", "variants", "prices", "aliases", "id", "stock", "reviews"])
def test_duplicate_rejects_fields_outside_allowlist(flag: str) -> None:
    """Reject attempts to clone identity, commerce or historic data."""
    with pytest.raises(ValidationError):
        schemas.DuplicateProduct.model_validate(
            {"expected_version": 1, "name": "New", "slug": "new", flag: True}
        )
