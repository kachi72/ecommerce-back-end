from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient
from redis.asyncio import Redis

from ekumidayomi.api.v1.admin_catalogue import get_admin_context
from ekumidayomi.auth.dependencies import current_actor
from ekumidayomi.catalogue import admin_service, errors, schemas
from ekumidayomi.core.application import create_app
from ekumidayomi.core.errors import ApplicationError
from ekumidayomi.core.settings import Settings
from ekumidayomi.db.dependencies import get_unit_of_work
from ekumidayomi.users.errors import AuthenticationRequiredError, PermissionDeniedError


async def test_admin_preview_and_write_contract(
    test_settings: Settings, monkeypatch: pytest.MonkeyPatch, fake_redis: Redis
) -> None:
    """Verify private headers, creation, version conflicts and safe error envelopes."""
    app = create_app(test_settings)
    app.state.redis = fake_redis
    app.dependency_overrides[get_unit_of_work] = lambda: AsyncMock()
    app.dependency_overrides[current_actor] = lambda: object()
    key = uuid4()
    preview = schemas.ProductPreview(
        product=schemas.ProductDetail(
            id=key,
            slug="draft",
            name="Draft",
            short_description="",
            description="",
            material=None,
            care_instructions=None,
            fit_notes=None,
            options=(),
            variants=(),
        ),
        status="draft",
        version=1,
        publish_starts_at=None,
        publish_ends_at=None,
    )
    monkeypatch.setattr(admin_service, "preview", AsyncMock(return_value=preview))
    monkeypatch.setattr(
        admin_service, "create_category", AsyncMock(return_value=schemas.ResourceId(id=key))
    )
    monkeypatch.setattr(
        admin_service,
        "archive_product",
        AsyncMock(side_effect=errors.ProductVersionConflictError()),
    )
    root = "/api/v1/admin/catalogue"
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        result = await client.get(f"{root}/products/{key}/preview")
        assert result.status_code == 200 and result.json()["status"] == "draft"
        assert result.headers["cache-control"] == "private, no-store"
        created = await client.post(
            root + "/categories", json={"name": "Dresses", "slug": "dresses", "position": 0}
        )
        assert created.status_code == 201 and created.json() == {"id": str(key)}
        conflict = await client.post(f"{root}/products/{key}/archive", json={"expected_version": 1})
        assert conflict.status_code == 409
        assert conflict.json()["error"]["code"] == errors.ProductVersionConflictError.code


@pytest.mark.parametrize("error", [AuthenticationRequiredError(), PermissionDeniedError()])
async def test_private_reads_preserve_access_errors(
    test_settings: Settings, error: ApplicationError
) -> None:
    """Translate denied admin reads through the shared error handlers."""
    app = create_app(test_settings)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:

        async def denied() -> None:
            """Reject this request at the dependency boundary."""
            raise error

        app.dependency_overrides[get_admin_context] = denied
        result = await client.get("/api/v1/admin/catalogue/products")
        assert result.status_code == error.status_code
        assert result.json()["error"]["code"] == error.code
