"""Check durable administrator access and atomic option value ordering."""

from uuid import uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from ekumidayomi.audit.model import AuditRecord
from ekumidayomi.auth.model import AuthSession
from ekumidayomi.auth.settings import AuthSettings
from ekumidayomi.catalogue import admin_service, errors, repository, schemas
from ekumidayomi.catalogue.dependencies import get_variant_reference_checker
from ekumidayomi.core.types import utc_now
from ekumidayomi.db.uow import SqlAlchemyUnitOfWork
from ekumidayomi.tests.integration.catalogue.conftest import CatalogueCase
from ekumidayomi.users.errors import AuthenticationRequiredError
from ekumidayomi.users.model import User


@pytest.mark.parametrize("revoked", [False, True], ids=["inactive-admin", "revoked-session"])
async def test_disabled_admin_cannot_preview_or_archive(
    catalogue_case: CatalogueCase,
    database_connection: AsyncConnection,
    revoked: bool,
) -> None:
    """Recheck the durable principal even when an admin actor was previously issued."""
    case = catalogue_case
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as tx:
        if revoked:
            await tx.session.execute(
                sa.update(AuthSession)
                .where(AuthSession.id == case.actor.session_id)
                .values(revoked_at=utc_now())
            )
        else:
            await tx.session.execute(
                sa.update(User).where(User.id == case.actor.user_id).values(is_active=False)
            )
        await tx.commit()
    async with SqlAlchemyUnitOfWork(factory) as tx:
        ctx = admin_service.AdminContext(
            tx, case.actor, AuthSettings(), get_variant_reference_checker(), "denied"
        )
        with pytest.raises(AuthenticationRequiredError):
            await admin_service.preview(ctx, case.product)
        with pytest.raises(AuthenticationRequiredError):
            await admin_service.archive_product(
                ctx, case.product, schemas.ObservedVersion(expected_version=case.version)
            )
    async with SqlAlchemyUnitOfWork(factory) as check:
        product = await repository.find_product(check, case.product)
        assert (
            product is not None
            and product.status == "published"
            and product.version == case.version
        )
        assert not await check.session.scalar(
            sa.select(sa.exists().where(AuditRecord.correlation_id == "denied"))
        )


async def test_value_reorder_commits_only_valid_permutation(
    catalogue_case: CatalogueCase,
    database_connection: AsyncConnection,
) -> None:
    """Observe the new order from a fresh UoW after a subsequent invalid edit."""
    case = catalogue_case
    factory = async_sessionmaker(database_connection, expire_on_commit=False)
    async with SqlAlchemyUnitOfWork(factory) as tx:
        ctx = admin_service.AdminContext(
            tx, case.actor, AuthSettings(), get_variant_reference_checker(), "valid"
        )
        draft = await admin_service.duplicate_product(
            ctx,
            case.product,
            schemas.DuplicateProduct(
                expected_version=case.version,
                name="Sample",
                slug="sample",
                copy_options=True,
            ),
        )
        editor = await admin_service.product_editor(ctx, draft.id)
        option = editor.options[0]
        first = option.values[0].id
        second = await admin_service.create_value(
            ctx,
            draft.id,
            option.id,
            schemas.OptionValueWrite(
                expected_version=editor.product.version,
                value="Other",
            ),
        )
        editor = await admin_service.product_editor(ctx, draft.id)
        await admin_service.reorder_values(
            ctx,
            draft.id,
            option.id,
            schemas.CatalogueOrder(
                expected_version=editor.product.version,
                ids=(second.id, first),
            ),
        )
        editor = await admin_service.product_editor(ctx, draft.id)
        version = editor.product.version
    async with SqlAlchemyUnitOfWork(factory) as tx:
        ctx = admin_service.AdminContext(
            tx, case.actor, AuthSettings(), get_variant_reference_checker(), "invalid"
        )
        with pytest.raises(errors.VariantOrderError):
            await admin_service.reorder_values(
                ctx,
                draft.id,
                option.id,
                schemas.CatalogueOrder(
                    expected_version=version,
                    ids=(second.id, uuid4()),
                ),
            )
    async with SqlAlchemyUnitOfWork(factory) as check:
        current = await repository.option_views(check, draft.id)
        assert [v.id for v in current[0].values] == [second.id, first]
        product = await repository.find_product(check, draft.id)
        assert product is not None and product.version == version
        assert not await check.session.scalar(
            sa.select(sa.exists().where(AuditRecord.correlation_id == "invalid"))
        )
